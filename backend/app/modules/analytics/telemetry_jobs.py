"""Sample printer telemetry at the chosen interval through the reconciler."""

import asyncio
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta

from printstash_core.printers.models import PrinterSnapshot, ProviderError
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import utcnow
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
from app.modules.analytics.retention import retention_days
from app.modules.analytics.telemetry import (
    TelemetrySample,
    append_duckdb,
    from_snapshot,
    recorded_printers,
)
from app.modules.analytics.telemetry_sampling import active_interval, current_sampling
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
_NETWORK_TIMEOUT = 3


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


async def sample_printers(
    printers: Sequence[Printer],
    active: dict[int, int],
    sampled_at: datetime,
    build: Callable[[Printer], PrinterProviderClient],
) -> list[TelemetrySample]:
    admission = asyncio.Semaphore(10)

    async def sample(printer: Printer) -> TelemetrySample | None:
        assert printer.id is not None
        client = build(printer)
        if not client.capabilities.can_live_status:
            return None
        async with admission:
            try:
                payload = await asyncio.wait_for(
                    client.query_status(), timeout=_NETWORK_TIMEOUT
                )
            except ProviderError, TimeoutError:
                return from_snapshot(printer.id, sampled_at, None, None)
        snapshot = PrinterSnapshot.from_legacy_payload(payload)
        return from_snapshot(printer.id, sampled_at, snapshot, active.get(printer.id))

    samples = await asyncio.gather(*(sample(printer) for printer in printers))
    return [result for result in samples if result is not None]


def _sample(ctx: JobContext) -> None:
    config = configured_analytics()
    if config is None:
        return
    _, occurrence = ctx.subject_key.split("@", 1)
    sampled_at = datetime.fromisoformat(occurrence)
    with get_session_factory().scoped_session() as session:
        sampling = current_sampling(session)
        if not sampling.enabled:
            return
        printers = list(session.exec(select(Printer).where(live(Printer))))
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
    if ctx.attempt > 1:
        # The DuckDB commit can precede both the vault marker and the Job
        # acknowledgement. Repair that batch even if its last printer
        # has since been retired.
        recorded = recorded_printers(config.path, sampled_at)
        if ctx.cancelled():
            return
        if recorded:
            _announce(ctx, sampled_at, recorded)
            return
        # Never backdate a new reading. Retention-only passes still need to
        # apply their cutoff and have no live readings to sample.
        if printers and utcnow() >= sampled_at + timedelta(
            seconds=sampling.interval.seconds
        ):
            ctx.finish(JobOutcome.CANCELLED, error="telemetry_occurrence_expired")
            return
    samples = run_async(
        sample_printers(printers, active, sampled_at, provider_builder())
    )
    if ctx.cancelled():
        return
    with get_session_factory().scoped_session() as session:
        retention = retention_days(session)
    config.path.parent.mkdir(parents=True, exist_ok=True)
    append_duckdb(
        config.path, samples, retention, interval=sampling.interval, at=sampled_at
    )
    if samples:
        _announce(ctx, sampled_at, (result.printer_id for result in samples))


def _announce(
    ctx: JobContext, sampled_at: datetime, printer_ids: Iterable[int]
) -> None:
    with get_session_factory().scoped_session() as session:
        started = session.get(AnalyticsTelemetryStart, 1)
        if started is None:
            session.add(AnalyticsTelemetryStart(sampled_at=sampled_at))
            session.commit()
            wake_summary = True
        else:
            # Samples arrive much more often than prints finish. A racing
            # finish remains visible to the next sample and the periodic sweep.
            try:
                wake_summary = summary_needs_pass(session, started.sampled_at)
            except SQLAlchemyError:
                # The reading is durable. A failed shortcut must not turn
                # it into a failed sample or suppress summary discovery.
                logger.exception("could not check for pending thermal summaries")
                wake_summary = True
    if wake_summary:
        ctx.nudge(JobKind.ANALYTICS_TELEMETRY_SUMMARY)
    for printer_id in printer_ids:
        events.printer_telemetry_changed(printer_id)


def definition() -> JobDefinition:
    return JobDefinition(
        name=JobKind.ANALYTICS_TELEMETRY,
        lane=LaneName.PERIODIC,
        steps=(Step("analytics.telemetry.sample", _sample),),
        source=ScheduleSource(
            JobKind.ANALYTICS_TELEMETRY, _schedule, settlement_cron=_cadence
        ),
        label="Printer telemetry samples",
        survives_restore=False,
    )
