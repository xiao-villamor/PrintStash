"""Keep a restored queue away from printers until an operator releases each job.

A backup says what was waiting when it was taken. The same print may have run
since, and a restored address may now belong to another device. No record in the
restored database can tell, so only a person can put a job back in the queue.
"""

from sqlalchemy import update
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    PrintJob,
    PrintJobState,
    RestoreHoldReason,
    User,
)
from app.db.scopes import live
from app.modules.printing import dispatch_leases


def hold_all(session: Session) -> None:
    """Hold queued jobs and settle interrupted uploads as unknown. Repeatable."""
    session.exec(
        update(PrintJob)
        .where(
            col(PrintJob.state) == PrintJobState.QUEUED,
            col(PrintJob.hold_reason).is_distinct_from(RestoreHoldReason.RESTORED),
        )
        .values(
            hold_reason=RestoreHoldReason.RESTORED,
            hold_reason_before_restore=col(PrintJob.hold_reason),
            updated_at=utcnow(),
        )
    )
    uploading = session.exec(
        select(PrintJob)
        .where(col(PrintJob.state) == PrintJobState.UPLOADING, live(PrintJob))
        .order_by(col(PrintJob.id))
    ).all()
    for job in uploading:
        dispatch_leases.settle_as_unknown(session, job)


def release(session: Session, job: PrintJob, operator: User) -> bool:
    """Lift one job's restore hold, back to the filament hold it had, if any."""
    now = utcnow()
    return (
        session.exec(
            update(PrintJob)
            .where(
                col(PrintJob.id) == job.id,
                col(PrintJob.state) == PrintJobState.QUEUED,
                col(PrintJob.hold_reason) == RestoreHoldReason.RESTORED,
                live(PrintJob),
            )
            .values(
                hold_reason=col(PrintJob.hold_reason_before_restore),
                hold_reason_before_restore=None,
                operator_decided_by=operator.id,
                operator_decided_at=now,
                updated_by=operator.id,
                updated_at=now,
            )
        ).rowcount
        == 1
    )
