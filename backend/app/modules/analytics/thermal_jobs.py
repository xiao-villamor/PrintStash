"""Freeze thermal summaries in the transactional vault after prints finish."""

from collections.abc import Sequence
from datetime import datetime

from printstash_core.printers.bambu_families import has_chamber_sensor
from sqlmodel import Session, col, select

from app.core.time import ensure_utc
from app.db.models import (
    AnalyticsTelemetryStart,
    JobKind,
    LaneName,
    Metadata,
    Printer,
    PrinterProvider,
    PrintJob,
    PrintJobState,
    PrintTelemetrySummary,
    WorkPriority,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.modules.analytics.configuration import configured_analytics
from app.modules.analytics.duckdb_telemetry import sample_seconds
from app.modules.analytics.jobs import nudge_projection
from app.modules.analytics.telemetry_sampling import current_sampling
from app.modules.analytics.thermal import summarize
from app.modules.work import jobs
from app.modules.work.contracts import JobContext, JobDefinition, Step, WorkItem

_TERMINAL = (PrintJobState.COMPLETED, PrintJobState.FAILED, PrintJobState.CANCELLED)


def _measures_chamber(printer: Printer | None) -> bool:
    """Whether stored chamber samples came from a sensor.

    Bambu models without one were once sampled with the constant they report.
    """
    return (
        printer is None
        or printer.provider is not PrinterProvider.BAMBU_LAN
        or has_chamber_sensor(printer.bambu_serial or "")
    )


def _pending_ids(
    session: Session, since: datetime, *, limit: int
) -> Sequence[int | None]:
    return session.exec(
        select(col(PrintJob.id))
        .outerjoin(
            PrintTelemetrySummary,
            col(PrintTelemetrySummary.print_job_id) == PrintJob.id,
        )
        .where(
            live(PrintJob),
            col(PrintJob.state).in_(_TERMINAL),
            col(PrintJob.started_at).is_not(None),
            col(PrintJob.finished_at) >= since,
            col(PrintTelemetrySummary.print_job_id).is_(None),
        )
        .order_by(col(PrintJob.finished_at), col(PrintJob.id))
        .limit(limit)
    ).all()


def summary_needs_pass(session: Session, since: datetime) -> bool:
    # A Job may still need repair even after its summary was committed.
    return bool(_pending_ids(session, since, limit=1)) or jobs.any_active(
        session, (JobKind.ANALYTICS_TELEMETRY_SUMMARY,)
    )


class ThermalSummarySource:
    def pending(self, session: Session, *, now: datetime, limit: int) -> list[WorkItem]:
        if (
            configured_analytics() is None
            or limit <= 0
            or not current_sampling(session).enabled
        ):
            return []
        started = session.get(AnalyticsTelemetryStart, 1)
        if started is None:
            return []
        ids = _pending_ids(session, started.sampled_at, limit=limit)
        return [
            WorkItem(subject_key=str(job_id), priority=WorkPriority.BACKFILL)
            for job_id in ids
            if job_id is not None
        ]

    def next_due(self, session: Session, *, now: datetime) -> None:
        return None


def _summarize(ctx: JobContext) -> None:
    config = configured_analytics()
    if config is None:
        return
    job_id = int(ctx.subject_key)
    with get_session_factory().scoped_session() as session:
        sampling = current_sampling(session)
        if not sampling.enabled:
            return
        job = session.get(PrintJob, job_id)
        if job is None or job.started_at is None or job.finished_at is None:
            return
        if session.get(PrintTelemetrySummary, job_id) is not None:
            return
        metadata = session.exec(
            select(Metadata).where(Metadata.file_id == job.file_id)
        ).first()
        nozzle = metadata.nozzle_temperature_c if metadata else None
        bed = metadata.bed_temperature_c if metadata else None
        chamber = (
            "chamber_c"
            if _measures_chamber(session.get(Printer, job.printer_id))
            else "NULL"
        )
        start = ensure_utc(job.started_at)
        end = ensure_utc(job.finished_at)
        from app.modules.analytics.duckdb_projection import connect

        with connect(config.path) as analytics:
            cursor = analytics.execute(
                f"""
                SELECT sampled_at, nozzle_c, bed_c, {chamber}, {sample_seconds(analytics)}
                FROM printer_telemetry
                WHERE printer_id = ? AND print_job_id = ? AND sampled_at BETWEEN ? AND ?
                  AND state != 'offline'
                ORDER BY sampled_at
                """,
                [
                    job.printer_id,
                    job_id,
                    start.replace(tzinfo=None),
                    end.replace(tzinfo=None),
                ],
            )
            readings = (
                row
                for batch in iter(lambda: cursor.fetchmany(1024), [])
                for row in batch
            )
            summary = summarize(
                job_id,
                start,
                end,
                nozzle,
                bed,
                readings,
                interval_seconds=sampling.interval.seconds,
            )
        session.add(summary)
        session.commit()
    nudge_projection()


def definition() -> JobDefinition:
    return JobDefinition(
        name=JobKind.ANALYTICS_TELEMETRY_SUMMARY,
        lane=LaneName.PERIODIC,
        steps=(Step("analytics.telemetry.summarize_print", _summarize),),
        source=ThermalSummarySource(),
        label="Print telemetry summary",
    )
