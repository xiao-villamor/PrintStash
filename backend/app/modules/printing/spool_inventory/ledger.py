"""Balance changes in the caller's locked inventory transaction."""

from decimal import Decimal
from hashlib import sha256
from math import isfinite
from uuid import uuid4

from sqlalchemy import event
from sqlalchemy.orm import SessionTransaction
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc
from app.db.models import (
    LocalSpool,
    LocalSpoolMovement,
    PrintJob,
    PrintJobState,
    ProductionAttempt,
    SpoolMovementKind,
    SpoolReservationAttempt,
    StockAttemptState,
)
from app.db.models.production_attempts import ProductionAttemptSource
from app.db.stored_ids import stored_id
from app.modules.printing import spoolman_editing
from app.modules.printing.spool_inventory import source
from app.modules.work import events

_NOTICE = "inventory_changed_after_commit"


def mark_changed(
    session: Session, spool: LocalSpool | None = None, *, added: bool = False
) -> None:
    changes = session.info.setdefault(_NOTICE, {})
    if spool is not None:
        changes.setdefault(stored_id(spool), added)


def _announce(session: Session) -> None:
    if session.in_nested_transaction():
        return
    changes = session.info.pop(_NOTICE, None)
    if changes is not None:
        events.inventory_changed()
        for spool_id, added in changes.items():
            events.spool_changed(spool_id, added=added)


def _discard(session: Session, previous: SessionTransaction) -> None:
    if not previous.nested:
        session.info.pop(_NOTICE, None)


event.listen(Session, "after_commit", _announce)
event.listen(Session, "after_soft_rollback", _discard)


def append_movement(
    session: Session,
    spool: LocalSpool,
    balance_mg: int,
    *,
    kind: SpoolMovementKind,
    reason: str,
    operation_id: str,
    digest: str,
    actor_id: int | None,
) -> None:
    session.add(
        LocalSpoolMovement(
            spool_id=stored_id(spool),
            kind=kind,
            delta_mg=balance_mg - spool.remaining_mg,
            balance_mg=balance_mg,
            reason=reason,
            operation_id=operation_id,
            request_digest=digest,
            actor_id=actor_id,
        )
    )
    mark_changed(session, spool)
    spool.remaining_mg = balance_mg
    spool.revision += 1


def deduct_reviewed(
    session: Session,
    spool_id: int,
    revision: int,
    grams: Decimal,
    *,
    attempt_id: int,
    actor_id: int,
) -> None:
    """Apply one measured share while the stock and attempt are locked."""
    roll = session.get(LocalSpool, spool_id, populate_existing=True)
    if roll is None or roll.archived or roll.revision != revision:
        raise OperationError("spool_changed", kind=ErrorKind.CONFLICT)
    used = int(grams * 1000)
    if not 0 < used <= roll.remaining_mg:
        raise OperationError("spool_balance_negative", kind=ErrorKind.UNPROCESSABLE)
    append_movement(
        session,
        roll,
        roll.remaining_mg - used,
        kind=SpoolMovementKind.ADJUST,
        reason=f"Stock review #{attempt_id}",
        operation_id=str(uuid4()),
        digest=sha256(f"review:{attempt_id}:{spool_id}:{used}".encode()).hexdigest(),
        actor_id=actor_id,
    )


def active_usage(session: Session) -> dict[int, float]:
    """Current printer counters, separate from settled stock and reservations."""
    target = source.stock_target(*spoolman_editing.read(session))
    if target is None or not source.is_local_target(target):
        return {}
    rows = session.exec(
        select(PrintJob, SpoolReservationAttempt)
        .join(
            SpoolReservationAttempt, col(SpoolReservationAttempt.job_id) == PrintJob.id
        )
        .where(
            col(PrintJob.state).in_([PrintJobState.PRINTING, PrintJobState.PAUSED]),
            PrintJob.spool_selection_target == target,
            SpoolReservationAttempt.selection_target == target,
            SpoolReservationAttempt.state == StockAttemptState.COMMAND_PENDING,
            SpoolReservationAttempt.dispatch_number == PrintJob.dispatch_attempts,
        )
    )
    totals: dict[int, int] = {}
    for job, attempt in rows:
        grams = job.filament_used_g
        if (
            job.spool_id is None
            or attempt.printer_id != job.printer_id
            or attempt.plate_index != job.plate_index
            or set(attempt.demands_g) != {str(job.spool_id)}
            or grams is None
            or not isfinite(grams)
            or grams <= 0
        ):
            continue
        totals[job.spool_id] = totals.get(job.spool_id, 0) + round(grams * 1000)
    return {key: value / 1000 for key, value in totals.items()}


def charge_measured_run(
    session: Session,
    job: PrintJob,
    attempt: SpoolReservationAttempt,
    run: ProductionAttempt,
) -> bool:
    """Only a confirmed single-roll command with measured usage can settle itself."""
    grams = run.filament_used_g
    if (
        attempt.state != StockAttemptState.COMMAND_PENDING
        or attempt.dispatch_number != job.dispatch_attempts
        or run.source != ProductionAttemptSource.VAULT
        or run.state
        not in {PrintJobState.COMPLETED, PrintJobState.FAILED, PrintJobState.CANCELLED}
        or run.observed_finished_at is None
        or job.spool_id is None
        or set(attempt.demands_g) != {str(job.spool_id)}
        or grams is None
        or not isfinite(grams)
        or grams <= 0
        or run.filament_used_mm is None
        or not isfinite(run.filament_used_mm)
        or run.filament_used_mm <= 0
        or attempt.selection_target
        != source.stock_target(*spoolman_editing.read(session))
    ):
        return False
    started = job.start_requested_at or run.observed_started_at
    if started is None:
        return False
    spool = session.get(LocalSpool, job.spool_id, populate_existing=True)
    used = round(Decimal(str(grams)) * 1000)
    if spool is None or spool.archived or not 0 < used <= spool.remaining_mg:
        return False
    latest = session.exec(
        select(LocalSpoolMovement.created_at)
        .where(LocalSpoolMovement.spool_id == job.spool_id)
        .order_by(col(LocalSpoolMovement.id).desc())
        .limit(1)
    ).first()
    if latest is None or ensure_utc(latest) >= ensure_utc(started):
        return False
    append_movement(
        session,
        spool,
        spool.remaining_mg - used,
        kind=SpoolMovementKind.ADJUST,
        reason=f"Print #{job.id}",
        operation_id=str(uuid4()),
        digest=sha256(f"attempt:{run.id}:{used}".encode()).hexdigest(),
        actor_id=None,
    )
    return True
