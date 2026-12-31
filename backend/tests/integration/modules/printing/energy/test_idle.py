"""Idle evidence from the real hub and a scripted provider subscription."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from sqlalchemy import text
from sqlmodel import Session, col, select

from app.db.models import Printer, PrinterProvider
from app.db.models.energy import EnergyBinding, EnergyConnection, EnergyHealth
from app.db.models.energy_alerts import (
    EnergyAlertKind,
    EnergyAlertRule,
    EnergyIdleInterval,
)
from app.db.session import get_session_factory
from app.modules.printing import printer_hub, run_reconciliation
from app.modules.printing.energy import alerts
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_provider import PrinterProviderClient
from app.runtime.realtime import InProcessBus
from tests._statements import StatementLog
from tests.factories import build_printer
from tests.factories.energy_meters import Meter

START = datetime(2026, 1, 15, 12, tzinfo=UTC)
STANDBY = {"print_stats": {"state": "standby"}}
RECOVERED = STANDBY | {"webhooks": {"state": "ready"}}
type Frame = tuple[float, dict[str, Any]]


@dataclass
class Clock:
    seconds: float = 0
    wall_offset: float = 0

    def monotonic(self) -> float:
        return self.seconds

    def utcnow(self) -> datetime:
        return START + timedelta(seconds=self.seconds + self.wall_offset)


class Provider:
    def __init__(
        self,
        clock: Clock,
        frames: Sequence[Frame],
        *,
        stop: bool = True,
        fail: bool = False,
    ) -> None:
        self.clock = clock
        self.frames = frames
        self.stop = stop
        self.fail = fail

    async def query_status(self) -> dict[str, Any]:
        return {"result": {"status": STANDBY}}

    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        stop_event: asyncio.Event,
    ) -> None:
        for seconds, status in self.frames:
            self.clock.seconds = seconds
            await on_status(status)
        if self.fail:
            raise RuntimeError("scripted status disconnect")
        if self.stop:
            stop_event.set()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(printer_hub, "time", clock)
    monkeypatch.setattr(printer_hub, "utcnow", clock.utcnow)
    monkeypatch.setattr(run_reconciliation, "utcnow", clock.utcnow)
    return clock


def _rule(
    db_session: Session,
    printer_id: int,
    *,
    enabled: bool = True,
    from_second: float = -1,
) -> None:
    db_session.add(
        EnergyAlertRule(
            printer_id=printer_id,
            kind=EnergyAlertKind.HIGH_IDLE,
            enabled=enabled,
            version=1,
            window_minutes=5,
            min_coverage_percent=80,
            threshold=25,
            created_at=_at(from_second),
            updated_at=_at(from_second),
            updated_by=None,
            next_evaluation_at=_at(0),
        )
    )
    db_session.commit()


def _at(seconds: float) -> datetime:
    return START.replace(tzinfo=None) + timedelta(seconds=seconds)


def _intervals(db_session: Session) -> list[tuple[datetime, datetime]]:
    return list(
        db_session.exec(
            select(
                col(EnergyIdleInterval.started_at), col(EnergyIdleInterval.ended_at)
            ).order_by(col(EnergyIdleInterval.started_at))
        )
    )


async def _run(printer_id: int, *providers: Provider) -> None:
    sessions = iter(providers)
    hub = PrinterHub(
        InProcessBus(),
        session_factory=get_session_factory(),
        provider_builder=lambda _: cast(PrinterProviderClient, next(sessions)),
    )
    await hub._run_printer(printer_id, asyncio.Event())


@pytest.fixture
def printer_id(threaded_hub_db: None, db_session: Session) -> int:
    printer_id = build_printer(db_session).id
    assert printer_id is not None
    return printer_id


class TestIdle:
    @pytest.mark.asyncio
    async def test_persists_idle_from_live_observations(
        self, printer_id: int, db_session: Session, clock: Clock
    ) -> None:
        _rule(db_session, printer_id)
        await _run(printer_id, Provider(clock, [(0, STANDBY), (60, STANDBY)]))

        assert _intervals(db_session) == [(_at(0), _at(60))]

    @pytest.mark.asyncio
    async def test_bootstrap_does_not_seed_stream_evidence(
        self, printer_id: int, db_session: Session, clock: Clock
    ) -> None:
        _rule(db_session, printer_id)
        await _run(printer_id, Provider(clock, [(60, STANDBY)]))

        assert _intervals(db_session) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "cut",
        [
            {"print_stats": {"state": "printing"}},
            {"print_stats": {"state": "paused"}},
            {"print_stats": {"state": "prepare"}},
            {"print_stats": {"state": "future-provider-state"}},
            {"print_stats": {"state": None}},
            {"print_stats": {"state": "complete"}},
            {"webhooks": {"state": "ready"}},
            {"webhooks": {"state": "startup"}},
            STANDBY | {"webhooks": {"state": "shutdown"}},
            STANDBY | {"idle_timeout": {"state": "Printing"}},
            STANDBY | {"virtual_sdcard": {"is_active": True}},
            {},
        ],
    )
    async def test_interruptions_cut_idle_evidence(
        self, printer_id: int, db_session: Session, clock: Clock, cut: dict[str, Any]
    ) -> None:
        _rule(db_session, printer_id)
        await _run(
            printer_id,
            Provider(
                clock, [(0, STANDBY), (15, cut), (60, RECOVERED), (120, RECOVERED)]
            ),
        )

        assert _intervals(db_session) == [(_at(60), _at(120))]

    @pytest.mark.asyncio
    async def test_unrelated_deltas_do_not_confirm_idle(
        self, printer_id: int, db_session: Session, clock: Clock
    ) -> None:
        _rule(db_session, printer_id)
        temperature = {"extruder": {"temperature": 24.0}}
        await _run(
            printer_id,
            Provider(
                clock,
                [(0, STANDBY), (30, temperature), (60, temperature), (61, STANDBY)],
            ),
        )

        assert _intervals(db_session) == []

    @pytest.mark.asyncio
    async def test_gap_cuts_idle_evidence(
        self, printer_id: int, db_session: Session, clock: Clock
    ) -> None:
        _rule(db_session, printer_id)
        await _run(
            printer_id, Provider(clock, [(0, STANDBY), (61, STANDBY), (121, STANDBY)])
        )

        assert _intervals(db_session) == [(_at(61), _at(121))]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("offset", [-45, 45])
    async def test_clock_step_cuts_idle_evidence(
        self, printer_id: int, db_session: Session, clock: Clock, offset: float
    ) -> None:
        class SteppingProvider(Provider):
            async def subscribe_status(
                self,
                on_status: Callable[[dict[str, Any]], Awaitable[None]],
                *,
                stop_event: asyncio.Event,
            ) -> None:
                await on_status(STANDBY)
                self.clock.wall_offset = offset
                await super().subscribe_status(on_status, stop_event=stop_event)

        _rule(db_session, printer_id, from_second=-120)
        await _run(printer_id, SteppingProvider(clock, [(30, STANDBY), (90, STANDBY)]))

        assert _intervals(db_session) == [(_at(30 + offset), _at(90 + offset))]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("fail", [False, True])
    async def test_stream_exit_cuts_idle_evidence(
        self, printer_id: int, db_session: Session, clock: Clock, fail: bool
    ) -> None:
        _rule(db_session, printer_id)
        await _run(
            printer_id,
            Provider(clock, [(0, STANDBY), (30, STANDBY)], stop=False, fail=fail),
            Provider(clock, [(60, STANDBY), (120, STANDBY)]),
        )

        assert _intervals(db_session) == [(_at(60), _at(120))]

    @pytest.mark.asyncio
    async def test_restart_does_not_restore_pending_evidence(
        self, printer_id: int, db_session: Session, clock: Clock
    ) -> None:
        _rule(db_session, printer_id)
        await _run(printer_id, Provider(clock, [(0, STANDBY), (30, STANDBY)]))
        await _run(printer_id, Provider(clock, [(60, STANDBY), (120, STANDBY)]))

        assert _intervals(db_session) == [(_at(60), _at(120))]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("rule_state", ["missing", "disabled", "enabled-late"])
    async def test_idle_history_requires_existing_enabled_rule(
        self, printer_id: int, db_session: Session, clock: Clock, rule_state: str
    ) -> None:
        if rule_state == "disabled":
            _rule(db_session, printer_id, enabled=False)
        if rule_state == "enabled-late":
            _rule(db_session, printer_id, from_second=1)
        await _run(
            printer_id, Provider(clock, [(0, STANDBY), (60, STANDBY), (120, STANDBY)])
        )

        expected = [(_at(60), _at(120))] if rule_state == "enabled-late" else []
        assert _intervals(db_session) == expected

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("provider_kind", "frame", "verified"),
        [
            (PrinterProvider.BAMBU_LAN, STANDBY, True),
            (
                PrinterProvider.OCTOPRINT,
                {"print_stats": {"state": "standby", "message": "Operational"}},
                True,
            ),
            (PrinterProvider.OCTOPRINT, STANDBY, False),
            (PrinterProvider.ELEGOO_CENTAURI, STANDBY, False),
            (PrinterProvider.PRUSALINK, STANDBY, False),
        ],
    )
    async def test_provider_evidence_requires_a_state_with_known_provenance(
        self,
        threaded_hub_db: None,
        db_session: Session,
        clock: Clock,
        provider_kind: PrinterProvider,
        frame: dict[str, Any],
        verified: bool,
    ) -> None:
        printer_id = build_printer(db_session, provider=provider_kind).id
        assert printer_id is not None
        _rule(db_session, printer_id)
        await _run(printer_id, Provider(clock, [(0, frame), (60, frame)]))

        assert _intervals(db_session) == ([(_at(0), _at(60))] if verified else [])

    @pytest.mark.asyncio
    async def test_idle_evidence_stays_within_evaluation_budget(
        self, printer_id: int, db_session: Session, clock: Clock
    ) -> None:
        _rule(db_session, printer_id)
        frames = [(seconds, STANDBY) for seconds in range(0, 301, 5)]
        await _run(printer_id, Provider(clock, frames))

        assert _intervals(db_session) == [
            (_at(s), _at(s + 60)) for s in range(0, 300, 60)
        ]

    @pytest.mark.asyncio
    async def test_heartbeat_cadence_is_preserved(
        self, printer_id: int, db_session: Session, clock: Clock
    ) -> None:
        _rule(db_session, printer_id)
        frames = [(seconds, STANDBY) for seconds in range(0, 121, 5)]
        log = StatementLog()
        with log.recording():
            await _run(printer_id, Provider(clock, frames))

        writes = [
            item
            for item in log.statements
            if item.sql.startswith("UPDATE printers SET")
        ]
        assert len(writes) == 5

    @pytest.mark.asyncio
    async def test_idle_failure_preserves_heartbeat(
        self,
        printer_id: int,
        db_session: Session,
        clock: Clock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        _rule(db_session, printer_id)
        db_session.execute(
            text(
                "CREATE TRIGGER reject_idle BEFORE INSERT ON energy_idle_intervals "
                "BEGIN SELECT RAISE(ABORT, 'rejected idle evidence'); END"
            )
        )
        db_session.commit()
        try:
            await _run(printer_id, Provider(clock, [(0, STANDBY), (60, STANDBY)]))
        finally:
            db_session.execute(text("DROP TRIGGER reject_idle"))
            db_session.commit()

        assert "idle evidence write failed" in caplog.text
        assert db_session.get_one(Printer, printer_id).last_seen_at == _at(60)
        assert _intervals(db_session) == []

    @pytest.mark.asyncio
    async def test_idle_alert_uses_hub_evidence(
        self, printer_id: int, db_session: Session, clock: Clock
    ) -> None:
        _rule(db_session, printer_id)
        meter = Meter(db_session, printer_id)
        binding_id = meter.bind(start=_at(-3600))
        binding = db_session.get_one(EnergyBinding, binding_id)
        connection = db_session.get_one(EnergyConnection, binding.connection_id)
        connection.health = EnergyHealth.CONNECTED
        for minute in range(6):
            meter.reading(binding_id, _at(60 * minute), 2000 * minute)
        db_session.commit()

        frames = [(seconds, STANDBY) for seconds in range(0, 301, 30)]
        await _run(printer_id, Provider(clock, frames))

        assert alerts.evaluate(db_session, now=_at(300))["opened"] == 1
