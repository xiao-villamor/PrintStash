"""Read and acknowledge the durable revision of an analytics subject."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import text, tuple_, update
from sqlmodel import Session, col, select

from app.db.models import AnalyticsChange, AnalyticsFactKind, JobKind
from app.modules.work.submission import nudge_after_commit

_BATCH_SIZE = 256

type CostOwner = Literal[
    AnalyticsFactKind.COST_ATTEMPT,
    AnalyticsFactKind.COST_LOT,
    AnalyticsFactKind.COST_SHIPMENT,
    AnalyticsFactKind.COST_PERIOD,
    AnalyticsFactKind.COST_METER,
]
type CostChanges = Mapping[CostOwner, Sequence[int]]
COST_OWNERS: tuple[CostOwner, ...] = (
    AnalyticsFactKind.COST_ATTEMPT,
    AnalyticsFactKind.COST_LOT,
    AnalyticsFactKind.COST_SHIPMENT,
    AnalyticsFactKind.COST_PERIOD,
    AnalyticsFactKind.COST_METER,
)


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


def _record(
    session: Session, kind: AnalyticsFactKind, subject_ids: Iterable[int]
) -> None:
    """Advance each revision in the source transaction.

    Writers advance the revision even during a refresh, so acknowledging the
    earlier revision cannot lose a concurrent change. No projection database
    is opened on this path.
    """
    changes = [
        {"kind": kind.value, "subject": subject} for subject in sorted(set(subject_ids))
    ]
    if not changes:
        return
    session.execute(
        text(
            "INSERT INTO analytics_changes (fact_kind, subject_id, revision, applied_revision) "
            "VALUES (:kind, :subject, 1, 0) ON CONFLICT (fact_kind, subject_id) "
            "DO UPDATE SET revision = analytics_changes.revision + 1"
        ),
        changes,
    )
    nudge_after_commit(session, JobKind.ANALYTICS_PROJECT)


def invalidate_costs(session: Session) -> None:
    """Reconcile every financial fact, for a write whose owners are not known."""
    _record(session, AnalyticsFactKind.COST_LEDGER, [1])


def record_cost_changes(
    session: Session, owner: CostOwner, subject_ids: Iterable[int]
) -> None:
    """Name the only financial records whose projected facts this write moved."""
    _record(session, owner, subject_ids)


def pending_cost_changes(
    session: Session,
) -> dict[AnalyticsFactKind, list[PendingPrintJob]]:
    pending = {
        kind: [PendingPrintJob(*row) for row in session.exec(pending_query(kind))]
        for kind in (AnalyticsFactKind.COST_LEDGER, *COST_OWNERS)
    }
    return {kind: changes for kind, changes in pending.items() if changes}


def changed_cost_owners(
    pending: Mapping[AnalyticsFactKind, Sequence[PendingPrintJob]],
) -> CostChanges | None:
    """The records to replace, or None when only a full pass covers the changes."""
    if AnalyticsFactKind.COST_LEDGER in pending:
        return None
    return {
        owner: [change.subject_id for change in pending[owner]]
        for owner in COST_OWNERS
        if owner in pending
    }
