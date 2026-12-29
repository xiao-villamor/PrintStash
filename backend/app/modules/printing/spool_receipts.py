"""Receipt identity shared by consumption, history and production attempts.

The live reference follows one dispatch. A retry retires that reference but
keeps finalized evidence and its physical claim for accounting and replay.
These operations borrow the caller's transaction and never send a debit.
"""

from sqlmodel import Session, col, select

from app.core.time import ensure_utc
from app.db.models import PrintJob, SpoolConsumptionReceipt
from app.db.models.spool_consumption import SpoolConsumptionBasis as Basis
from app.db.models.spool_consumption import SpoolConsumptionState as State


def for_job(session: Session, job_id: int) -> SpoolConsumptionReceipt | None:
    """The receipt of what the printer measured. A print has at most one."""
    return session.exec(
        select(SpoolConsumptionReceipt).where(
            col(SpoolConsumptionReceipt.print_job_ref) == job_id,
            SpoolConsumptionReceipt.basis == Basis.MEASURED,
        )
    ).one_or_none()


def current_finalized_id(session: Session, job: PrintJob) -> int | None:
    if job.spool_selection_target is None or job.spool_id is None or job.id is None:
        return None
    receipt = for_job(session, job.id)
    if (
        receipt is None
        or receipt.state is State.OBSERVING
        or receipt.spool_selection_target != job.spool_selection_target
        or receipt.spool_id != job.spool_id
        or receipt.printer_id != job.printer_id
        or (
            job.start_requested_at is not None
            and ensure_utc(receipt.created_at) < ensure_utc(job.start_requested_at)
        )
    ):
        return None
    return receipt.id


def retire_for_retry(session: Session, job_id: int) -> None:
    for receipt in session.exec(
        select(SpoolConsumptionReceipt).where(
            col(SpoolConsumptionReceipt.print_job_ref) == job_id
        )
    ).all():
        if receipt.state is State.OBSERVING:
            session.delete(receipt)
        else:
            receipt.print_job_ref = None
