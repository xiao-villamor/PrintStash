"""Database fence shared by all PrintStash paths that talk to a printer to dispatch."""

from datetime import datetime, timedelta

from printstash_core.printers.models import ProviderError
from sqlalchemy import and_, case, delete, inspect, literal, or_, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    DispatchResolution,
    PrintDispatchResolution,
    Printer,
    PrinterDispatchLease,
    PrintJob,
    PrintJobState,
)
from app.db.models.types import DISPATCH_OUTCOME_UNKNOWN as OUTCOME_UNKNOWN
from app.db.scopes import live
from app.db.session import get_session_factory
from app.modules.printing.production_costing import restore_launch_cost

DISPATCH_LEASE_MAX_AGE = timedelta(minutes=30)
START_OBSERVATION_MAX_AGE = timedelta(minutes=1)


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


def stranded_attempts(now: datetime):
    cutoff = now - DISPATCH_LEASE_MAX_AGE
    return (
        select(PrintJob)
        .outerjoin(
            PrinterDispatchLease, col(PrinterDispatchLease.job_id) == col(PrintJob.id)
        )
        .where(
            PrintJob.state == PrintJobState.UPLOADING,
            live(PrintJob),
            or_(
                PrinterDispatchLease.acquired_at <= cutoff,
                and_(
                    col(PrinterDispatchLease.job_id).is_(None),
                    or_(
                        col(PrintJob.dispatch_claimed_at).is_not(None),
                        PrintJob.created_at <= cutoff,
                    ),
                ),
            ),
        )
    )


def _lock_uploading(session: Session, job_id: int) -> bool:
    # Dispatch transitions take the job lock before the lease lock. This
    # serializes start and reconciliation across API processes on both stores.
    return (
        session.execute(
            update(PrintJob)
            .where(PrintJob.id == job_id, PrintJob.state == PrintJobState.UPLOADING)
            .values(updated_at=PrintJob.updated_at)
        ).rowcount
        == 1
    )


def acquire_publication(session: Session, printer_id: int, job_id: int) -> bool:
    return _lock_uploading(session, job_id) and acquire(session, printer_id, job_id)


def reconcile_attempt(session: Session, job: PrintJob, now: datetime) -> bool:
    assert job.id is not None
    if not _lock_uploading(session, job.id):
        return False
    lease = (
        session.get(PrinterDispatchLease, job.printer_id, populate_existing=True)
        if job.printer_id is not None
        else None
    )
    if (
        lease is not None
        and lease.job_id == job.id
        and ensure_utc(lease.acquired_at) > now - DISPATCH_LEASE_MAX_AGE
    ):
        return False
    if job.printer_id is not None and job.connect_operation is None:
        printer = session.get(Printer, job.printer_id)
        if printer is not None and printer.connect_binding is not None:
            # Connect only publishes files in this path. Without an explicit
            # start ID there can be no physical start to reconcile or replay.
            return fail(session, job.id, "connect_offline")
    if not fail(session, job.id, OUTCOME_UNKNOWN):
        return False
    if lease is None and job.printer_id is not None:
        acquire(session, job.printer_id, job.id)
    return True


def begin_start(job_id: int) -> datetime:
    """Fence the command before issuing it, including after a long transfer."""
    with get_session_factory().scoped_session() as session:
        if not _lock_uploading(session, job_id):
            raise ProviderError(OUTCOME_UNKNOWN, code=OUTCOME_UNKNOWN)
        job = session.get_one(PrintJob, job_id)
        now = utcnow().replace(tzinfo=None)
        if job.start_requested_at is not None:
            raise ProviderError(OUTCOME_UNKNOWN, code=OUTCOME_UNKNOWN)
        result = session.execute(
            update(PrinterDispatchLease)
            .where(
                PrinterDispatchLease.job_id == job_id,
                PrinterDispatchLease.acquired_at > now - DISPATCH_LEASE_MAX_AGE,
            )
            .values(acquired_at=now)
        )
        if result.rowcount != 1:
            raise ProviderError(OUTCOME_UNKNOWN, code=OUTCOME_UNKNOWN)
        job.start_requested_at = now
        job.start_confirmed_at = None
        session.add(job)
        session.commit()
        return now


def confirm_start(session: Session, job_id: int, requested_at: datetime) -> bool:
    """Record the successful acknowledgement of this exact command once."""
    now = utcnow().replace(tzinfo=None)
    state = col(PrintJob.state)
    started_at = col(PrintJob.started_at)
    uploading = state == PrintJobState.UPLOADING
    columns = inspect(PrintJob).columns
    acknowledged = session.exec(
        update(PrintJob)
        .where(
            col(PrintJob.id) == job_id,
            col(PrintJob.start_requested_at) == requested_at,
            col(PrintJob.start_confirmed_at).is_(None),
            col(PrintJob.finished_at).is_(None),
            state.in_(
                (PrintJobState.UPLOADING, PrintJobState.PRINTING, PrintJobState.PAUSED)
            ),
            live(PrintJob),
        )
        .values(
            start_confirmed_at=now,
            # CASE literals need the mapped enum and timestamp types on both stores.
            state=case(
                (uploading, literal(PrintJobState.STARTED, columns.state.type)),
                else_=state,
            ),
            started_at=case(
                (uploading, literal(now, columns.started_at.type)), else_=started_at
            ),
            error=None,
            retryable=False,
            blocked_reason=None,
            updated_at=now,
        )
        .returning(col(PrintJob.id))
    ).scalar_one_or_none()
    if acknowledged is None:
        return False
    release(session, job_id)
    return True


def start_matches_request(
    job: PrintJob, provider_started_at: datetime, *, before: datetime
) -> bool:
    requested_at = job.start_requested_at
    if requested_at is None:
        return False
    reported = ensure_utc(provider_started_at)
    return timedelta(0) <= reported - ensure_utc(
        requested_at
    ) <= START_OBSERVATION_MAX_AGE and reported <= ensure_utc(before)


def confirmed_start_matches_run(job: PrintJob, provider_started_at: datetime) -> bool:
    requested_at = job.start_requested_at
    confirmed_at = job.start_confirmed_at
    finished_at = job.finished_at
    return (
        requested_at is not None
        and confirmed_at is not None
        and finished_at is not None
        and ensure_utc(requested_at)
        <= ensure_utc(confirmed_at)
        <= ensure_utc(finished_at)
        and start_matches_request(job, provider_started_at, before=finished_at)
    )


def fresh_start_request(job: PrintJob, now: datetime) -> bool:
    return (
        job.start_requested_at is not None
        and timedelta(0)
        <= ensure_utc(now) - ensure_utc(job.start_requested_at)
        <= START_OBSERVATION_MAX_AGE
    )


def has_start_intent(session: Session, job: PrintJob, now: datetime) -> bool:
    """A transfer lease alone never grants a live report the queued plan."""
    if job.printer_id is None or not fresh_start_request(job, now):
        return False
    lease = session.get(PrinterDispatchLease, job.printer_id)
    return lease is not None and lease.job_id == job.id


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
        "production_cost": None,
    }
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
        "retryable": resolution is DispatchResolution.DID_NOT_PRINT
        and job.connect_operation is None,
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
    if resolution is DispatchResolution.REBOUND:
        restore_launch_cost(job)
    session.add(
        PrintDispatchResolution(
            job_id=job.id, resolution=resolution, resolved_by=actor_id
        )
    )
    release(session, job.id)
    return True
