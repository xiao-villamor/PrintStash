"""Resolve a series range with the same access checks as printer history."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlmodel import Session, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc
from app.db.models import PrinterRole, PrintJob, User
from app.db.models.printing import ACTIVE_PRINT_STATES
from app.db.scopes import live
from app.modules.analytics.series_window import SeriesWindowError
from app.modules.identity.printer_rbac import require_printer_role

_WARMUP = timedelta(minutes=5)


@dataclass(frozen=True)
class SeriesScope:
    printer_id: int
    start: datetime
    end: datetime


def resolve_series_scope(
    session: Session,
    user: User,
    printer_id: int | None,
    start: datetime | None,
    end: datetime | None,
    job_id: int | None,
) -> SeriesScope:
    if job_id is None:
        if printer_id is None or start is None or end is None:
            raise SeriesWindowError("Provide printer_id with both from and to")
        require_printer_role(session, user, printer_id, PrinterRole.VIEW)
        return SeriesScope(printer_id, start, end)

    if start is not None or end is not None:
        raise SeriesWindowError("Use job_id or explicit time bounds")
    job = session.exec(
        select(PrintJob).where(PrintJob.id == job_id, live(PrintJob))
    ).first()
    if (
        job is None
        or job.printer_id is None
        or (printer_id is not None and job.printer_id != printer_id)
    ):
        raise OperationError("print_job_not_found", kind=ErrorKind.NOT_FOUND)
    require_printer_role(session, user, job.printer_id, PrinterRole.VIEW)
    if job.started_at is None or (
        job.finished_at is None and job.state not in ACTIVE_PRINT_STATES
    ):
        raise SeriesWindowError("This print does not have a recorded telemetry range")
    start = ensure_utc(job.started_at)
    end = (
        ensure_utc(job.finished_at)
        if job.finished_at is not None
        else datetime.now(UTC)
    )
    if end <= start:
        raise SeriesWindowError("This print does not have a valid telemetry range")
    return SeriesScope(job.printer_id, start - _WARMUP, end)
