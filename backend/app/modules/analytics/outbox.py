"""Read and acknowledge the durable revision of an analytics subject."""

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import text, tuple_, update
from sqlmodel import Session, col, select

from app.db.models import AnalyticsChange, AnalyticsFactKind, JobKind
from app.modules.work.submission import nudge_after_commit

_BATCH_SIZE = 256


@dataclass(frozen=True)
class PendingPrintJob:
    subject_id: int
    revision: int


def pending_print_jobs(session: Session) -> list[PendingPrintJob]:
    return [PendingPrintJob(*row) for row in session.exec(pending_print_job_query())]


def pending_print_job_query():
    return pending_query(AnalyticsFactKind.PRINT_JOB)


def pending_query(kind: AnalyticsFactKind | None = None):
    query = (
        select(
            col(AnalyticsChange.subject_id),
            col(AnalyticsChange.revision),
        )
        .where(
            col(AnalyticsChange.applied_revision) < col(AnalyticsChange.revision),
        )
        .order_by(col(AnalyticsChange.fact_kind), col(AnalyticsChange.subject_id))
        .limit(_BATCH_SIZE)
    )
    return (
        query.where(col(AnalyticsChange.fact_kind) == kind)
        if kind is not None
        else query
    )


def acknowledge_print_jobs(session: Session, changes: Sequence[PendingPrintJob]) -> int:
    return acknowledge(session, AnalyticsFactKind.PRINT_JOB, changes)


def acknowledge(
    session: Session, kind: AnalyticsFactKind, changes: Sequence[PendingPrintJob]
) -> int:
    """Acknowledge exact revisions, preserving changes made since the read."""
    acknowledged = session.execute(
        update(AnalyticsChange)
        .where(
            col(AnalyticsChange.fact_kind) == kind,
            tuple_(col(AnalyticsChange.subject_id), col(AnalyticsChange.revision)).in_(
                [(change.subject_id, change.revision) for change in changes]
            ),
            col(AnalyticsChange.applied_revision) < col(AnalyticsChange.revision),
        )
        .values(applied_revision=col(AnalyticsChange.revision))
        .returning(col(AnalyticsChange.subject_id))
    )
    return len(acknowledged.fetchall())


def invalidate_costs(session: Session) -> None:
    """Coalesce financial changes under one revision in the source transaction.

    The DuckDB cost tables form a single snapshot. Writers change the revision
    even during a refresh, so acknowledging the earlier revision cannot lose a
    concurrent receipt. No projection database is opened on this path.
    """
    session.execute(
        text(
            "INSERT INTO analytics_changes (fact_kind, subject_id, revision, applied_revision) "
            "VALUES (:kind, 1, 1, 0) ON CONFLICT (fact_kind, subject_id) "
            "DO UPDATE SET revision = analytics_changes.revision + 1"
        ),
        {"kind": AnalyticsFactKind.COST_LEDGER.value},
    )
    nudge_after_commit(session, JobKind.ANALYTICS_PROJECT)
