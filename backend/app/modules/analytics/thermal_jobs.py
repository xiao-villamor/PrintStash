"""Freeze thermal summaries in the transactional vault after prints finish."""

from datetime import datetime

from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.time import ensure_utc
from app.db.models import (
    AnalyticsTelemetryStart,
    JobKind,
    LaneName,
    Metadata,
    PrintJob,
    PrintJobState,
    PrintTelemetrySummary,
    WorkPriority,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.modules.analytics.configuration import DuckDBConfig, configured_analytics
from app.modules.analytics.jobs import nudge_projection
from app.modules.analytics.outbox import record_print_change
from app.modules.analytics.thermal import summarize
from app.modules.work.contracts import JobContext, JobDefinition, Step, WorkItem

_TERMINAL = (PrintJobState.COMPLETED, PrintJobState.FAILED, PrintJobState.CANCELLED)


class ThermalSummarySource:
    def pending(self, session: Session, *, now: datetime, limit: int) -> list[WorkItem]:
        if (
            not settings.analytics_telemetry_enabled
            or configured_analytics() is None
            or limit <= 0
        ):
            return []
        started = session.get(AnalyticsTelemetryStart, 1)
        if started is None:
            return []
        ids = session.exec(
            select(col(PrintJob.id))
            .outerjoin(
                PrintTelemetrySummary,
                col(PrintTelemetrySummary.print_job_id) == PrintJob.id,
            )
            .where(
                live(PrintJob),
                col(PrintJob.state).in_(_TERMINAL),
                col(PrintJob.started_at).is_not(None),
                col(PrintJob.finished_at) >= started.sampled_at,
                col(PrintTelemetrySummary.print_job_id).is_(None),
            )
            .order_by(col(PrintJob.finished_at), col(PrintJob.id))
            .limit(limit)
        )
        return [
            WorkItem(subject_key=str(job_id), priority=WorkPriority.BACKFILL)
            for job_id in ids
            if job_id is not None
        ]

    def next_due(self, session: Session, *, now: datetime) -> None:
        return None


def _summarize(ctx: JobContext) -> None:
    config = configured_analytics()
    if config is None or not settings.analytics_telemetry_enabled:
        return
    job_id = int(ctx.subject_key)
    with get_session_factory().scoped_session() as session:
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
        start = ensure_utc(job.started_at)
        end = ensure_utc(job.finished_at)
        if isinstance(config, DuckDBConfig):
            from app.modules.analytics.duckdb_projection import connect

            with connect(config.path) as analytics:
                cursor = analytics.execute(
                    """
                    SELECT sampled_at, nozzle_c, bed_c, chamber_c FROM printer_telemetry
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
                summary = summarize(job_id, start, end, nozzle, bed, readings)
        else:
            from app.modules.analytics.clickhouse_projection import connect

            with (
                connect(config) as client,
                client.query_row_block_stream(
                    """
                SELECT sampled_at, nozzle_c, bed_c, chamber_c FROM printer_telemetry
                WHERE printer_id = %(printer_id)s AND print_job_id = %(job_id)s AND state != 'offline'
                  AND sampled_at BETWEEN toDateTime64(%(start)s, 6, 'UTC') AND toDateTime64(%(end)s, 6, 'UTC')
                ORDER BY sampled_at
                """,
                    parameters={
                        "printer_id": job.printer_id,
                        "job_id": job_id,
                        "start": start.replace(tzinfo=None).isoformat(sep=" "),
                        "end": end.replace(tzinfo=None).isoformat(sep=" "),
                    },
                ) as blocks,
            ):
                summary = summarize(
                    job_id,
                    start,
                    end,
                    nozzle,
                    bed,
                    (row for block in blocks for row in block),
                )
        session.add(summary)
        record_print_change(session, job_id)
        session.commit()
    nudge_projection()


def definition() -> JobDefinition:
    return JobDefinition(
        name=JobKind.ANALYTICS_TELEMETRY_SUMMARY,
        lane=LaneName.MAINTENANCE,
        steps=(Step("analytics.telemetry.summarize_print", _summarize),),
        source=ThermalSummarySource(),
        label="Print telemetry summary",
    )
