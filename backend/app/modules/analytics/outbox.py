"""Read and acknowledge the durable revision of an analytics subject."""

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import tuple_, update
from sqlmodel import Session, col, select

from app.db.models import AnalyticsChange, AnalyticsFactKind

_BATCH_SIZE = 256


@dataclass(frozen=True)
class PendingPrintJob:
    subject_id: int
    revision: int


def pending_print_jobs(session: Session) -> list[PendingPrintJob]:
    return [PendingPrintJob(*row) for row in session.exec(pending_print_job_query())]


def pending_print_job_query():
    return (
        select(
            col(AnalyticsChange.subject_id),
            col(AnalyticsChange.revision),
        )
        .where(
            AnalyticsChange.fact_kind == AnalyticsFactKind.PRINT_JOB,
            col(AnalyticsChange.applied_revision) < col(AnalyticsChange.revision),
        )
        .order_by(col(AnalyticsChange.subject_id))
        .limit(_BATCH_SIZE)
    )


def acknowledge_print_jobs(session: Session, changes: Sequence[PendingPrintJob]) -> int:
    """Acknowledge exact revisions, preserving changes made since the read."""
    acknowledged = session.execute(
        update(AnalyticsChange)
        .where(
            col(AnalyticsChange.fact_kind) == AnalyticsFactKind.PRINT_JOB,
            tuple_(col(AnalyticsChange.subject_id), col(AnalyticsChange.revision)).in_(
                [(change.subject_id, change.revision) for change in changes]
            ),
            col(AnalyticsChange.applied_revision) < col(AnalyticsChange.revision),
        )
        .values(applied_revision=col(AnalyticsChange.revision))
        .returning(col(AnalyticsChange.subject_id))
    )
    return len(acknowledged.fetchall())
