"""Keep a restored queue away from printers until an operator releases each job.

A backup says what was waiting when it was taken. The same print may have run
since, and a restored address may now belong to another device. No record in the
restored database can tell, so only a person can put a job back in the queue.
"""

from sqlalchemy import update
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    PrinterDispatchLease,
    PrintJob,
    PrintJobState,
    RestoreHoldReason,
    User,
)
from app.db.scopes import live
from app.modules.printing import dispatch_leases, slicer_prints

_ON_THE_PRINTER = (
    PrintJobState.STARTED,
    PrintJobState.PRINTING,
    PrintJobState.PAUSED,
)


def hold_all(session: Session) -> None:
    """Leave nothing a dispatcher could start or send over a print. Repeatable.

    Queued jobs wait for an operator, interrupted uploads become unknown, and an
    unfinished print reserves its printer until it is observed or resolved. A
    print a slicer asked for, and that never reached the queue, is refused.
    """
    slicer_prints.refuse_restored(session)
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
    unfinished = session.exec(
        select(PrintJob.id, PrintJob.printer_id)
        .where(col(PrintJob.state).in_(_ON_THE_PRINTER), live(PrintJob))
        .order_by(col(PrintJob.id).desc())
    ).all()
    for job_id, printer_id in unfinished:
        if (
            job_id is not None
            and printer_id is not None
            and session.get(PrinterDispatchLease, printer_id) is None
        ):
            dispatch_leases.acquire(session, printer_id, job_id)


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
