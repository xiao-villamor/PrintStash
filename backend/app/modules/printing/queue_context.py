"""What a job list tells about a job beyond its own row.

The size of its batch, until when maintenance holds it, and where its earlier
attempts failed. Every list reads it here for all its jobs at once.
"""

from collections import defaultdict
from collections.abc import Collection, Sequence
from datetime import datetime
from typing import TypedDict

from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    PrintBatch,
    PrintDispatchFailure,
    Printer,
    PrintJob,
    PrintJobState,
    ProductionAttempt,
    User,
)
from app.db.stored_ids import stored_id
from app.modules.identity import printer_rbac
from app.modules.printing import group_waits
from app.modules.printing.attempt_shares import was_resumed
from app.modules.printing.maintenance_windows import maintenance_ends
from app.schemas.printers import EarlierAttemptRead


class QueueContextFields(TypedDict):
    batch_quantity: int | None
    waits_for_maintenance_until: datetime | None
    earlier_attempts: list[EarlierAttemptRead]


def _batch_sizes(session: Session, jobs: Collection[PrintJob]) -> dict[int, int]:
    batches = {job.batch_id for job in jobs if job.batch_id is not None}
    if not batches:
        return {}
    rows = session.exec(
        select(PrintBatch.id, PrintBatch.quantity).where(
            col(PrintBatch.id).in_(batches)
        )
    )
    return {batch_id: quantity for batch_id, quantity in rows if batch_id is not None}


def _failed_starts(
    session: Session, job_ids: Collection[int]
) -> list[tuple[int, EarlierAttemptRead]]:
    rows = session.exec(
        select(PrintDispatchFailure).where(
            col(PrintDispatchFailure.job_id).in_(job_ids)
        )
    )
    return [
        (
            row.job_id,
            EarlierAttemptRead(
                printer_id=row.printer_id,
                printer_name=row.printer_name,
                error=row.error,
                failed_at=row.failed_at,
            ),
        )
        for row in rows
    ]


def _failed_prints(
    session: Session, job_ids: Collection[int]
) -> list[tuple[int, EarlierAttemptRead]]:
    rows = session.exec(
        select(ProductionAttempt, Printer.name)
        .outerjoin(Printer, col(Printer.id) == col(ProductionAttempt.printer_id))
        .where(
            col(ProductionAttempt.job_id).in_(job_ids),
            ~col(ProductionAttempt.is_current),
            ProductionAttempt.state == PrintJobState.FAILED,
        )
    )
    return [
        (
            attempt.historical_job_id,
            EarlierAttemptRead(
                printer_id=attempt.printer_id,
                printer_name=printer_name,
                error=attempt.error,
                failed_at=attempt.finished_at or attempt.created_at,
            ),
        )
        for attempt, printer_name in rows
        if not was_resumed(attempt)
    ]


def _earlier_attempts(
    session: Session, reader: User, job_ids: Collection[int]
) -> dict[int, list[EarlierAttemptRead]]:
    """Oldest first, without the printers the reader has no access to."""
    found = [*_failed_starts(session, job_ids), *_failed_prints(session, job_ids)]
    if found and not reader.is_superuser:
        visible = printer_rbac.accessible_printer_ids(session, reader)
        found = [entry for entry in found if entry[1].printer_id in visible]
    grouped: dict[int, list[EarlierAttemptRead]] = defaultdict(list)
    for job_id, attempt in sorted(
        found, key=lambda entry: ensure_utc(entry[1].failed_at)
    ):
        grouped[job_id].append(attempt)
    return grouped


def for_jobs(
    session: Session, reader: User, jobs: Sequence[PrintJob]
) -> dict[int, QueueContextFields]:
    if not jobs:
        return {}
    sizes = _batch_sizes(session, jobs)
    waiting = {
        stored_id(job): job.printer_id
        for job in jobs
        if job.state is PrintJobState.QUEUED and job.printer_id is not None
    }
    now = utcnow()
    ends = maintenance_ends(session, set(waiting.values()), now)
    group_ends = group_waits.maintenance_ends_for(session, reader, jobs, now)
    earlier = _earlier_attempts(session, reader, {stored_id(job) for job in jobs})
    return {
        job_id: {
            "batch_quantity": sizes.get(job.batch_id) if job.batch_id else None,
            "waits_for_maintenance_until": (
                ends.get(waiting[job_id])
                if job_id in waiting
                else group_ends.get(job_id)
            ),
            "earlier_attempts": earlier.get(job_id, []),
        }
        for job_id, job in ((stored_id(job), job) for job in jobs)
    }
