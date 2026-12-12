"""Produce bounded, opt-in idle evidence from a live provider subscription."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import ensure_utc
from app.db.models.energy_alerts import (
    EnergyAlertKind,
    EnergyAlertRule,
    EnergyIdleInterval,
)
from app.db.models.types import PrinterProvider
from app.modules.printing.energy.attribution import Interval

logger = get_logger(__name__)

_MAX_OBSERVATION_GAP_S = 60.0
_MAX_CLOCK_DRIFT_S = 1.0
# Disjoint spans of at least one minute stay below the evaluator's 1,500-row
# budget over a 24-hour window, even when frequent cuts prevent merging.
_MIN_INTERVAL_S = 60.0
_IDLE_STATES = frozenset({"standby", "idle", "ready"})


@dataclass(frozen=True, slots=True)
class _Observation:
    tick: float
    at: datetime

    def follows(self, earlier: _Observation) -> bool:
        elapsed = self.tick - earlier.tick
        wall = (self.at - earlier.at).total_seconds()
        return (
            0 < elapsed <= _MAX_OBSERVATION_GAP_S
            and 0 < wall <= _MAX_OBSERVATION_GAP_S
            and abs(wall - elapsed) <= _MAX_CLOCK_DRIFT_S
        )


class IdleSession:
    """Track only the endpoints of contiguous idle evidence in this subscription."""

    def __init__(self, provider: PrinterProvider) -> None:
        self._provider = provider
        self._closed = False
        self._start: _Observation | None = None
        self._last: _Observation | None = None

    def close(self) -> None:
        self._closed = True
        self._start = self._last = None

    def observe(self, frame: Mapping[str, object], tick: float, at: datetime) -> None:
        if self._closed:
            return

        webhooks = frame.get("webhooks")
        idle_timeout = frame.get("idle_timeout")
        sdcard = frame.get("virtual_sdcard")
        if (
            not frame
            or isinstance(webhooks, Mapping)
            and "state" in webhooks
            and webhooks["state"] != "ready"
            or isinstance(idle_timeout, Mapping)
            and "state" in idle_timeout
            and idle_timeout["state"] not in ("Idle", "Ready")
            or isinstance(sdcard, Mapping)
            and sdcard.get("is_active") is True
        ):
            self._start = self._last = None
            return

        # A telemetry delta without state can leave a pending observation in
        # place up to the gap limit. It cannot confirm or refresh that state.
        if "print_stats" not in frame and "webhooks" not in frame:
            return

        stats = frame.get("print_stats")
        if not isinstance(stats, Mapping) or not self._explicit_idle(stats):
            self._start = self._last = None
            return

        observation = _Observation(tick, ensure_utc(at).replace(tzinfo=None))
        if self._last is None or not observation.follows(self._last):
            self._start = observation
        self._last = observation

    def _explicit_idle(self, stats: Mapping[str, object]) -> bool:
        state = stats.get("state")
        if not isinstance(state, str) or state.lower() not in _IDLE_STATES:
            return False
        if self._provider is PrinterProvider.OCTOPRINT:
            # Its adapter also emits standby as a fallback for missing flags.
            return stats.get("message") == "Operational"
        # Other adapters can synthesize standby from missing provider state.
        return self._provider in (PrinterProvider.MOONRAKER, PrinterProvider.BAMBU_LAN)

    def take_interval(self, tick: float) -> Interval | None:
        start, end = self._start, self._last
        if (
            start is None
            or end is None
            or tick - end.tick > _MAX_OBSERVATION_GAP_S
            or end.tick - start.tick < _MIN_INTERVAL_S
            or (end.at - start.at).total_seconds() < _MIN_INTERVAL_S
        ):
            return None
        self._start = end
        return Interval(start.at, end.at)


def record(session: Session, printer_id: int, interval: Interval) -> None:
    """Stage idle evidence within the existing printer heartbeat transaction."""
    # The heartbeat UPDATE takes the normal printer write lock before the
    # opt-in check. A failed evidence write must leave that heartbeat usable.
    session.flush()
    try:
        with session.begin_nested():
            rule = EnergyAlertRule
            enabled = session.exec(
                select(col(rule.id)).where(
                    col(rule.printer_id) == printer_id,
                    col(rule.kind) == EnergyAlertKind.HIGH_IDLE,
                    col(rule.enabled),
                    col(rule.updated_at) <= interval.start,
                )
            ).first()
            if enabled is None:
                return

            evidence = EnergyIdleInterval
            end = col(evidence.ended_at)
            latest_end = session.exec(
                select(end)
                .where(col(evidence.printer_id) == printer_id)
                .order_by(end.desc())
                .limit(1)
            ).first()
            # A clock reset, duplicate or late heartbeat cannot overlap
            # evidence already saved by this or a previous subscription.
            if latest_end is not None and latest_end > interval.start:
                return
            session.add(
                EnergyIdleInterval(
                    printer_id=printer_id,
                    started_at=interval.start,
                    ended_at=interval.end,
                )
            )
    except SQLAlchemyError:
        logger.exception("idle evidence write failed for printer %s", printer_id)
