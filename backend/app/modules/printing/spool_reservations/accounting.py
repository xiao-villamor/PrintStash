"""Durable commitment transitions around possible physical use."""

from decimal import Decimal

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    PrintJob,
    ProductionAttempt,
    SpoolConsumptionReceipt,
    SpoolReservationAttempt,
    StockAttemptState,
)
from app.db.models.production_attempts import TERMINAL
from app.db.models.spool_consumption import (
    SpoolConsumptionBasis,
    SpoolConsumptionResolution,
    SpoolConsumptionState,
)
from app.modules.printing import print_spools, spoolman_editing
from app.modules.printing.spool_inventory import ledger
from app.modules.printing.spool_inventory import source as inventory_source

from .allocation import attempt_rows, receipt_accounted
from .inventory import connection, invalidate_spools, lock_stock, require_actor
from .types import StockAccounting, StockActor


def open_attempt(session: Session, job_id: int) -> SpoolReservationAttempt | None:
    return session.exec(
        select(SpoolReservationAttempt)
        .where(
            SpoolReservationAttempt.job_id == job_id,
            col(SpoolReservationAttempt.state).in_(
                (StockAttemptState.CLAIMED, StockAttemptState.COMMAND_PENDING)
            ),
        )
        .execution_options(populate_existing=True)
    ).one_or_none()


def stage_no_start(session: Session, job: PrintJob, *, confirmed: bool = False) -> None:
    if job.spool_selection_target is None or job.id is None:
        return
    lock_stock(session)
    attempt = open_attempt(session, job.id)
    if attempt is None:
        return
    if attempt.state == StockAttemptState.COMMAND_PENDING and not confirmed:
        return
    session.delete(attempt)
    if attempt.state == StockAttemptState.COMMAND_PENDING:
        invalidate_spools(
            session, attempt.selection_target, tuple(map(int, attempt.demands_g))
        )


def _current_production(
    session: Session, job: PrintJob, production_attempt_id: int | None = None
) -> ProductionAttempt | None:
    statement = select(ProductionAttempt).where(
        ProductionAttempt.job_id == job.id,
        col(ProductionAttempt.is_current).is_(True),
        col(ProductionAttempt.state).in_(TERMINAL),
        ProductionAttempt.printer_id == job.printer_id,
        ProductionAttempt.file_id == job.file_id,
        ProductionAttempt.plate_index
        == (
            job.plate_index if job.plate_index is not None else job.external_plate_index
        ),
    )
    if production_attempt_id is not None:
        statement = statement.where(ProductionAttempt.id == production_attempt_id)
    return session.exec(
        statement.execution_options(populate_existing=True)
    ).one_or_none()


def accounting_resolved(session: Session, job: PrintJob) -> bool:
    """Check only the current physical attempt, under the caller's stock lock."""
    if job.spool_selection_target is None or job.id is None:
        return False
    production = _current_production(session, job)
    if production is None or production.id is None:
        return False
    return (
        session.exec(
            select(col(SpoolReservationAttempt.id)).where(
                SpoolReservationAttempt.production_attempt_id == production.id,
                SpoolReservationAttempt.selection_target == job.spool_selection_target,
                SpoolReservationAttempt.state == StockAttemptState.SETTLED,
                col(SpoolReservationAttempt.reviewed_at).is_not(None),
                col(SpoolReservationAttempt.receipt_id).is_(None),
            )
        ).one_or_none()
        is not None
    )


def _terminal_for_production(
    session: Session, job: PrintJob, production: ProductionAttempt
) -> SpoolReservationAttempt | None:
    assert production.id is not None
    linked = session.exec(
        select(SpoolReservationAttempt).where(
            SpoolReservationAttempt.production_attempt_id == production.id
        )
    ).one_or_none()
    if linked is not None:
        return linked
    return session.exec(
        select(SpoolReservationAttempt).where(
            SpoolReservationAttempt.job_id == job.id,
            SpoolReservationAttempt.dispatch_number == job.dispatch_attempts,
            SpoolReservationAttempt.selection_target == job.spool_selection_target,
            col(SpoolReservationAttempt.production_attempt_id).is_(None),
            col(SpoolReservationAttempt.state).in_(
                (StockAttemptState.TERMINAL, StockAttemptState.SETTLED)
            ),
        )
    ).one_or_none()


def _legacy_attempt(
    session: Session, job: PrintJob, target: str
) -> SpoolReservationAttempt | None:
    assert job.id is not None
    snapshots = print_spools.spools_for_jobs(session, [job.id])
    plan = snapshots.get(job.id, print_spools.EMPTY).planned
    keys: dict[str, str | None] = {str(entry.spool.spool_id): None for entry in plan}
    if not keys:
        return None
    return SpoolReservationAttempt(
        job_id=job.id,
        printer_id=job.printer_id,
        plate_index=job.plate_index,
        selection_target=target,
        demands_g=keys,
        state=StockAttemptState.TERMINAL,
    )


def stage_terminal(
    session: Session,
    job: PrintJob,
    *,
    receipt_id: int | None = None,
    production_attempt_id: int | None = None,
    terminal_filament_mm: float | None = None,
) -> None:
    target = job.spool_selection_target
    if target is None or job.id is None:
        return
    lock_stock(session)
    session.flush()
    production = _current_production(session, job, production_attempt_id)
    if production_attempt_id is not None and production is None:
        raise OperationError("stock_attempt_mismatch", kind=ErrorKind.CONFLICT)
    attempt = (
        _terminal_for_production(session, job, production)
        if production is not None
        else None
    )
    attempt = attempt or open_attempt(session, job.id)
    if attempt is None and production is not None:
        # Legacy physical runs may finish after upgrade without a frozen grant.
        attempt = _legacy_attempt(session, job, target)
    if attempt is None:
        return
    if (
        attempt.job_id != job.id
        or attempt.selection_target != target
        or attempt.printer_id != job.printer_id
        or attempt.plate_index != job.plate_index
    ):
        raise OperationError("stock_attempt_mismatch", kind=ErrorKind.CONFLICT)
    attached = production is not None and attempt.production_attempt_id is None
    if attached:
        assert production is not None and production.id is not None
        attempt.production_attempt_id = production.id
    if attempt.state == StockAttemptState.SETTLED:
        if attached:
            attempt.version += 1
            session.add(attempt)
        return
    receipt = (
        session.get(SpoolConsumptionReceipt, receipt_id)
        if receipt_id is not None
        else None
    )
    if receipt is not None and receipt.state is SpoolConsumptionState.OBSERVING:
        receipt = None
    if receipt is not None and (
        (attempt.receipt_id is not None and attempt.receipt_id != receipt.id)
        or receipt.print_job_ref != job.id
        or receipt.printer_id != job.printer_id
        or (
            job.start_requested_at is not None
            and ensure_utc(receipt.created_at) < ensure_utc(job.start_requested_at)
        )
        or receipt.spool_selection_target != target
        or set(attempt.demands_g) != {str(receipt.spool_id)}
    ):
        raise OperationError("stock_receipt_mismatch", kind=ErrorKind.CONFLICT)
    if (
        attempt.id is not None
        and attempt.state == StockAttemptState.TERMINAL
        and (receipt_id is None or attempt.receipt_id == receipt_id)
        and not attached
    ):
        return
    charged = (
        inventory_source.is_local_target(target)
        and production is not None
        and receipt is None
        and terminal_filament_mm is not None
        and production.filament_used_mm == terminal_filament_mm
        and ledger.charge_measured_run(session, job, attempt, production)
    )
    attempt.dispatch_number = job.dispatch_attempts
    attempt.state = StockAttemptState.SETTLED if charged else StockAttemptState.TERMINAL
    if receipt is not None:
        attempt.receipt_id = receipt.id
    attempt.version += 1
    session.add(attempt)
    invalidate_spools(session, target, tuple(map(int, attempt.demands_g)))


def unsettled_demands(
    session: Session, production_attempt_id: int
) -> dict[int, Decimal]:
    """The planned grams of each spool of a finished print nobody accounted for.

    Empty when one of them is unknown, because then the print needs a person.
    """
    attempt = session.exec(
        select(SpoolReservationAttempt).where(
            SpoolReservationAttempt.production_attempt_id == production_attempt_id,
            SpoolReservationAttempt.state == StockAttemptState.TERMINAL,
            col(SpoolReservationAttempt.receipt_id).is_(None),
        )
    ).one_or_none()
    if attempt is None:
        return {}
    known = {
        int(spool_id): Decimal(grams)
        for spool_id, grams in attempt.demands_g.items()
        if grams is not None and Decimal(grams) > 0
    }
    return known if len(known) == len(attempt.demands_g) else {}


def _open_estimates(
    session: Session, production_attempt_id: int
) -> list[SpoolConsumptionReceipt]:
    """The estimates of the spools this print reserved.

    A tray nobody chose reserved nothing, so its receipt holds no stock.
    """
    return list(
        session.exec(
            select(SpoolConsumptionReceipt)
            .where(
                SpoolConsumptionReceipt.production_attempt_id == production_attempt_id,
                SpoolConsumptionReceipt.basis == SpoolConsumptionBasis.ESTIMATED,
                SpoolConsumptionReceipt.state == SpoolConsumptionState.NEEDS_REVIEW,
                col(SpoolConsumptionReceipt.feed_key).is_(None),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )


def settle_estimates(session: Session, production_attempt_id: int) -> None:
    """Release a print's stock once no estimate of it is left open."""
    lock_stock(session)
    attempt = session.exec(
        select(SpoolReservationAttempt)
        .where(
            SpoolReservationAttempt.production_attempt_id == production_attempt_id,
            SpoolReservationAttempt.state == StockAttemptState.TERMINAL,
        )
        .execution_options(populate_existing=True)
    ).one_or_none()
    if attempt is None or _open_estimates(session, production_attempt_id):
        return
    attempt.state = StockAttemptState.SETTLED
    attempt.version += 1
    session.add(attempt)
    invalidate_spools(
        session, attempt.selection_target, tuple(map(int, attempt.demands_g))
    )


def _close_estimates(
    session: Session,
    actor: StockActor,
    attempt: SpoolReservationAttempt,
    resolutions: dict[int, SpoolConsumptionResolution],
) -> None:
    """A review of the whole print also answers for its open estimates."""
    if attempt.production_attempt_id is None:
        return
    now = utcnow().replace(tzinfo=None)
    for receipt in _open_estimates(session, attempt.production_attempt_id):
        if receipt.flight_until is not None and receipt.flight_until > now:
            raise OperationError(
                "stock_accounting_not_reviewable", kind=ErrorKind.CONFLICT
            )
        assert receipt.spool_id is not None
        receipt.state = SpoolConsumptionState.RECONCILED
        receipt.resolution = resolutions[receipt.spool_id]
        receipt.resolved_at = now
        receipt.resolved_by = actor.user_id
        receipt.edit_version += 1


def read_accounting(session: Session, actor: StockActor) -> tuple[StockAccounting, ...]:
    require_actor(session, actor)
    edit, config = spoolman_editing.read(session)
    target = inventory_source.stock_target(edit, config)
    if target is None:
        return ()
    return tuple(
        StockAccounting(
            attempt.id,
            attempt.job_id,
            attempt.printer_id,
            attempt.plate_index,
            attempt.selection_target,
            tuple(sorted(map(int, attempt.demands_g))),
            attempt.version,
            attempt.receipt_id,
            attempt.production_attempt_id,
        )
        for attempt, receipt in sorted(
            attempt_rows(session, target), key=lambda row: row[0].id or 0
        )
        if attempt.id is not None
        and attempt.state == StockAttemptState.TERMINAL
        and not receipt_accounted(receipt, attempt)
    )


def stage_accounting_review(
    session: Session,
    actor: StockActor,
    attempt_id: int,
    *,
    expected_version: int,
    resolutions: dict[int, SpoolConsumptionResolution],
    deductions: dict[int, tuple[int, Decimal]] | None = None,
) -> None:
    lock_stock(session)
    require_actor(session, actor, lock=True)
    attempt = session.get(SpoolReservationAttempt, attempt_id, populate_existing=True)
    if attempt is None:
        raise OperationError("stock_attempt_not_found", kind=ErrorKind.NOT_FOUND)
    connection(session, attempt.selection_target)
    if attempt.version != expected_version:
        raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
    if attempt.state != StockAttemptState.TERMINAL or attempt.receipt_id is not None:
        raise OperationError("stock_accounting_not_reviewable", kind=ErrorKind.CONFLICT)
    if resolutions.keys() != {int(key) for key in attempt.demands_g}:
        raise OperationError(
            "stock_accounting_incomplete", kind=ErrorKind.UNPROCESSABLE
        )
    if deductions:
        if (
            not inventory_source.is_local_target(attempt.selection_target)
            or not deductions.keys() <= resolutions.keys()
        ):
            raise OperationError(
                "stock_accounting_not_reviewable", kind=ErrorKind.CONFLICT
            )
        for key, (revision, grams) in deductions.items():
            ledger.deduct_reviewed(
                session,
                key,
                revision,
                grams,
                attempt_id=attempt_id,
                actor_id=actor.user_id,
            )
    _close_estimates(session, actor, attempt, resolutions)
    attempt.state = StockAttemptState.SETTLED
    attempt.version += 1
    attempt.reviewed_by = actor.user_id
    attempt.reviewed_at = utcnow().replace(tzinfo=None)
    attempt.resolutions = {
        str(key): resolution.value for key, resolution in resolutions.items()
    }
    session.add(attempt)
    invalidate_spools(session, attempt.selection_target, resolutions.keys())
