"""Sample printer telemetry at the chosen interval through the reconciler."""

import asyncio
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from printstash_core.printers.models import PrinterSnapshot, ProviderError
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.telemetry_sampling import TelemetryInterval
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    AnalyticsTelemetryStart,
    JobKind,
    LaneName,
    Printer,
    PrintJob,
    PrintJobState,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.modules.analytics.configuration import configured_analytics
from app.modules.analytics.duckdb_telemetry import first_recorded_at, recorded_printers
from app.modules.analytics.retention import retention_days
from app.modules.analytics.telemetry import (
    TelemetrySample,
    append_samples,
    from_snapshot,
)
from app.modules.analytics.telemetry_sampling import active_interval
from app.modules.analytics.thermal_jobs import summary_needs_pass
from app.modules.printing.jobs import provider_builder
from app.modules.printing.printer_provider import PrinterProviderClient
from app.modules.work import events
from app.modules.work.async_steps import run_async
from app.modules.work.contracts import JobContext, JobDefinition, JobOutcome, Step
from app.modules.work.sources import ScheduleSource

logger = get_logger(__name__)

# With no printer to sample, a pass only applies retention to what is stored,
# which an hourly pass keeps within an hour of exact.
_RETENTION_ONLY = "0 * * * *"
_INTERVAL_BY_CRON = {interval.cron: interval for interval in TelemetryInterval}
_NETWORK_TIMEOUT = 3


class _NoPolling(StrEnum):
    RETENTION = "retention"
    LEGACY = "legacy"


@dataclass(frozen=True)
class _Occurrence:
    """Keep the original sampling window across retries and cadence changes."""

    at: datetime
    cadence: TelemetryInterval | _NoPolling

    @classmethod
    def parse(cls, subject_key: str) -> "_Occurrence":
        name, subject = subject_key.split("@", 1)
        if name != JobKind.ANALYTICS_TELEMETRY.value:
            raise ValueError("Unexpected telemetry subject")
        occurrence, separator, cadence = subject.partition("@")
        at = ensure_utc(datetime.fromisoformat(occurrence))
        if not separator:
            return cls(at, _NoPolling.LEGACY)
        if cadence == _NoPolling.RETENTION:
            return cls(at, _NoPolling.RETENTION)
        return cls(at, TelemetryInterval(cadence))

    @property
    def expires_at(self) -> datetime | None:
        if isinstance(self.cadence, TelemetryInterval):
            return self.at + timedelta(seconds=self.cadence.seconds)
        return None

    def rejection(self, *, has_printers: bool) -> str | None:
        # A committed reading always wins. Only check this on a ledger miss.
        now = utcnow()
        if now < self.at:
            return "telemetry_occurrence_not_due"
        if self.cadence is _NoPolling.LEGACY and has_printers:
            # The old subject cannot distinguish retention from a live poll.
            return "telemetry_occurrence_cadence_unknown"
        # Expiry forbids a new reading. With no remaining printers this
        # occurrence still owns retention at its original timestamp.
        if has_printers and self.expires_at is not None and now >= self.expires_at:
            return "telemetry_occurrence_expired"
        return None


def _schedule(session: Session) -> str | None:
    if configured_analytics() is None:
        return None
    return _cadence(session)


def _cadence(session: Session) -> str | None:
    interval = active_interval(session)
    if interval is None:
        return None
    has_printer = session.exec(select(Printer.id).where(live(Printer))).first()
    return interval.cron if has_printer is not None else _RETENTION_ONLY


def _occurrence_subject(expression: str, occurrence: datetime) -> str:
    cadence = (
        _NoPolling.RETENTION
        if expression == _RETENTION_ONLY
        else _INTERVAL_BY_CRON[expression].value
    )
    return f"{JobKind.ANALYTICS_TELEMETRY.value}@{occurrence.isoformat()}@{cadence}"


async def sample_printers(
    printers: Sequence[Printer],
    active: dict[int, int],
    sampled_at: datetime,
    build: Callable[[Printer], PrinterProviderClient],
    *,
    expires_at: datetime,
) -> list[TelemetrySample]:
    admission = asyncio.Semaphore(10)

    async def sample(printer: Printer) -> TelemetrySample | None:
        assert printer.id is not None
        client = build(printer)
        if not client.capabilities.can_live_status:
            return None
        async with admission:
            now = utcnow()
            if not sampled_at <= now < expires_at:
                return None
            remaining = (expires_at - now).total_seconds()
            try:
                payload = await asyncio.wait_for(
                    client.query_status(), timeout=min(_NETWORK_TIMEOUT, remaining)
                )
            except ProviderError, TimeoutError:
                payload = None
            # A provider may fail or finish after admission, including during
            # timeout cancellation. Only observations within the slot are valid.
            if not sampled_at <= utcnow() < expires_at:
                return None
        if payload is None:
            return from_snapshot(printer.id, sampled_at, None, None)
        snapshot = PrinterSnapshot.from_legacy_payload(payload)
        return from_snapshot(printer.id, sampled_at, snapshot, active.get(printer.id))

    samples = await asyncio.gather(*(sample(printer) for printer in printers))
    return [result for result in samples if result is not None]


def _active_prints(session: Session) -> dict[int, int]:
    active_rows = session.exec(
        select(col(PrintJob.printer_id), col(PrintJob.id))
        .where(
            live(PrintJob),
            col(PrintJob.printer_id).is_not(None),
            col(PrintJob.state).in_(
                (
                    PrintJobState.STARTED,
                    PrintJobState.PRINTING,
                    PrintJobState.PAUSED,
                )
            ),
        )
        .order_by(col(PrintJob.id))
    ).all()
    active = {}
    for printer_id, job_id in active_rows:
        assert printer_id is not None and job_id is not None
        active[printer_id] = job_id
    return active


def _sample(ctx: JobContext) -> None:
    config = configured_analytics()
    if config is None:
        return
    slot = _Occurrence.parse(ctx.subject_key)
    sampled_at = slot.at
    expires_at = slot.expires_at
    with get_session_factory().scoped_session() as session:
        current_interval = active_interval(session)
        marker = session.get(AnalyticsTelemetryStart, 1)
        started_at = ensure_utc(marker.sampled_at) if marker is not None else None
        printers = (
            list(session.exec(select(Printer).where(live(Printer))))
            if current_interval is not None and slot.cadence is not _NoPolling.RETENTION
            else []
        )
        active = _active_prints(session) if printers and expires_at is not None else {}

    from app.modules.analytics.duckdb_projection import connect

    with ExitStack() as stack:
        try:
            config.path.stat()
        except FileNotFoundError:
            analytics = None
        else:
            analytics = stack.enter_context(connect(config.path))

        # DBOS can replay an uncheckpointed step with the same attempt.
        recorded = (
            recorded_printers(analytics, sampled_at) if analytics is not None else []
        )
        if not recorded:
            if current_interval is None:
                return
            error = slot.rejection(has_printers=bool(printers))
            if error is not None:
                if not ctx.cancelled():
                    ctx.finish(JobOutcome.CANCELLED, error=error)
                return

        first_committed = (
            first_recorded_at(analytics)
            if analytics is not None and started_at is None
            else None
        )
        if (recorded or first_committed is not None) and ctx.cancelled():
            return
        samples: list[TelemetrySample] = []
        if not recorded and current_interval is not None:
            samples = (
                run_async(
                    sample_printers(
                        printers,
                        active,
                        sampled_at,
                        provider_builder(),
                        expires_at=expires_at,
                    )
                )
                if printers and expires_at is not None
                else []
            )
            if ctx.cancelled():
                return
        if first_committed is not None:
            # Persist the original boundary before retention can prune its
            # evidence. Do not dispatch a summary while this poll is pending.
            _record_start(first_committed)
        if not recorded and current_interval is not None:
            with get_session_factory().scoped_session() as session:
                retention = retention_days(session)
            if analytics is None:
                config.path.parent.mkdir(parents=True, exist_ok=True)
                analytics = stack.enter_context(connect(config.path))
            recorded = append_samples(
                analytics,
                samples,
                retention,
                interval=(
                    slot.cadence
                    if isinstance(slot.cadence, TelemetryInterval)
                    else current_interval
                ),
                at=sampled_at,
            )
    if not recorded and first_committed is None:
        return
    if started_at is None:
        if first_committed is None:
            _record_start(sampled_at)
        # Another periodic worker can run the instant we nudge it. The
        # summary is frozen once, so the final live reading must be durable.
        ctx.nudge(JobKind.ANALYTICS_TELEMETRY_SUMMARY)
    else:
        _wake_summary_if_needed(ctx, started_at)
    for printer_id in recorded:
        events.printer_telemetry_changed(printer_id)


def _record_start(sampled_at: datetime) -> None:
    with get_session_factory().scoped_session() as session:
        if session.get(AnalyticsTelemetryStart, 1) is None:
            session.add(AnalyticsTelemetryStart(sampled_at=sampled_at))
            session.commit()


def _wake_summary_if_needed(ctx: JobContext, started_at: datetime) -> None:
    with get_session_factory().scoped_session() as session:
        # A racing print finish remains visible to the next pass.
        try:
            wake_summary = summary_needs_pass(session, started_at)
        except SQLAlchemyError:
            # The reading is durable. A failed shortcut must not turn it
            # into a failed sample or suppress summary discovery.
            logger.exception("could not check for pending thermal summaries")
            wake_summary = True
    if wake_summary:
        ctx.nudge(JobKind.ANALYTICS_TELEMETRY_SUMMARY)


def definition() -> JobDefinition:
    return JobDefinition(
        name=JobKind.ANALYTICS_TELEMETRY,
        lane=LaneName.PERIODIC,
        steps=(Step("analytics.telemetry.sample", _sample),),
        source=ScheduleSource(
            JobKind.ANALYTICS_TELEMETRY,
            _schedule,
            settlement_cron=_cadence,
            occurrence_subject=_occurrence_subject,
        ),
        label="Printer telemetry samples",
        survives_restore=False,
    )
