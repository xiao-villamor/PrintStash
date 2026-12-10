"""Database fence shared by all PrintStash paths that talk to a printer to dispatch."""

from datetime import timedelta

from printstash_core.printers.models import ProviderError
from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    DispatchResolution,
    PrintDispatchResolution,
    PrinterDispatchLease,
    PrintJob,
    PrintJobState,
)
from app.db.session import get_session_factory

DISPATCH_LEASE_MAX_AGE = timedelta(minutes=30)
OUTCOME_UNKNOWN = "dispatch_outcome_unknown"


def acquire(session: Session, printer_id: int, job_id: int) -> bool:
    try:
        with session.begin_nested():
            session.add(PrinterDispatchLease(printer_id=printer_id, job_id=job_id))
            session.flush()
    except IntegrityError:
        if session.get(PrinterDispatchLease, printer_id) is None:
            raise
        return False
    return True


def begin_start(job_id: int) -> None:
    """Refresh the dispatch fence before starting after a long transfer."""
    now = utcnow()
    with get_session_factory().scoped_session() as session:
        result = session.execute(
            update(PrinterDispatchLease)
            .where(
                PrinterDispatchLease.job_id == job_id,
                PrinterDispatchLease.acquired_at > now - DISPATCH_LEASE_MAX_AGE,
                select(col(PrintJob.id))
                .where(PrintJob.id == job_id, PrintJob.state == PrintJobState.UPLOADING)
                .exists(),
            )
            .values(acquired_at=now)
        )
        if result.rowcount != 1:
            raise ProviderError(OUTCOME_UNKNOWN, code=OUTCOME_UNKNOWN)
        session.commit()


def release(session: Session, job_id: int) -> None:
    session.execute(
        delete(PrinterDispatchLease).where(PrinterDispatchLease.job_id == job_id)
    )


def fail(session: Session, job_id: int, code: str, *, queued: bool = False) -> bool:
    """Settle only our still-uploading attempt, so a live report can win."""
    now = utcnow()
    unknown = code == OUTCOME_UNKNOWN
    values = {
        "state": PrintJobState.FAILED,
        "error": code,
        "finished_at": now,
        "updated_at": now,
        "retryable": queued and not unknown,
    }
    # Keep launch estimates available for reconciliation of an ambiguous start.
    if not unknown:
        values["production_cost"] = None
    changed = (
        session.execute(
            update(PrintJob)
            .where(PrintJob.id == job_id, PrintJob.state == PrintJobState.UPLOADING)
            .values(**values)
        ).rowcount
        == 1
    )
    if changed and not unknown:
        release(session, job_id)
    return changed


def settle_unknown(
    session: Session,
    job: PrintJob,
    resolution: DispatchResolution,
    *,
    actor_id: int | None = None,
) -> bool:
    """Compare and set so an operator decision and an MQTT report cannot both win."""
    assert job.id is not None
    now = utcnow()
    values = {
        "error": None,
        "updated_at": now,
        "updated_by": actor_id,
        "retryable": resolution is DispatchResolution.DID_NOT_PRINT,
    }
    if resolution is DispatchResolution.REBOUND:
        values.update(state=PrintJobState.STARTED, started_at=now, finished_at=None)
    elif resolution is DispatchResolution.PRINTED:
        values.update(state=PrintJobState.COMPLETED, finished_at=now, progress=1.0)
    else:
        values.update(error="operator_confirmed_not_printed", production_cost=None)
    result = session.execute(
        update(PrintJob)
        .where(
            PrintJob.id == job.id,
            PrintJob.state == PrintJobState.FAILED,
            PrintJob.error == OUTCOME_UNKNOWN,
        )
        .values(**values)
    )
    if result.rowcount != 1:
        return False
    session.refresh(job)
    session.add(
        PrintDispatchResolution(
            job_id=job.id, resolution=resolution, resolved_by=actor_id
        )
    )
    release(session, job.id)
    return True
