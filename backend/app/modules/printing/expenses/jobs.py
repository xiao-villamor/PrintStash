"""Reconcile metering after physical completion without delaying the printer."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import cast as type_cast

from sqlalchemy import String, cast, func
from sqlalchemy.orm import QueryableAttribute, load_only
from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import ACTIVE_JOB_STATES, AnalyticsFactKind, Job, JobKind, LaneName
from app.db.models.attempt_receipts import AttemptSettlement, ReceiptState
from app.db.models.energy import EnergyBinding
from app.db.models.production_attempts import TERMINAL, ProductionAttempt
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.analytics.outbox import record_cost_changes
from app.modules.printing.expenses import attempt_receipts
from app.modules.work.contracts import JobContext, JobDefinition, Step, WorkItem
from app.modules.work.submission import nudge_after_commit

KIND = JobKind.PRINTING_SETTLE
PREFIX = "attempt/"


def request(
    session: Session, attempt: ProductionAttempt | Sequence[ProductionAttempt]
) -> None:
    """Schedule locked executions with the same grace period for a page or one run.

    A single metadata publication can resolve many attempts. Lock settlement
    rows in attempt order and keep the first deadline even on repeated evidence.
    """
    attempts = (attempt,) if isinstance(attempt, ProductionAttempt) else attempt
    terminal = [row for row in attempts if row.state in TERMINAL]
    if not terminal:
        return
    session.flush()
    printers: dict[int, int | None] = {}
    for row in terminal:
        assert row.id is not None
        printers[row.id] = row.printer_id
    existing = {
        work.attempt_id: work
        for work in session.exec(
            select(AttemptSettlement)
            .where(col(AttemptSettlement.attempt_id).in_(printers))
            .options(
                load_only(
                    type_cast("QueryableAttribute[int]", AttemptSettlement.attempt_id),
                    type_cast(
                        "QueryableAttribute[datetime | None]", AttemptSettlement.due_at
                    ),
                )
            )
            .order_by(col(AttemptSettlement.attempt_id))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    for identity, work in existing.items():
        if work.due_at is not None:
            del printers[identity]
    if not printers:
        return
    targets = {pid for pid in printers.values() if pid is not None}
    periods = (
        dict(
            session.exec(
                select(EnergyBinding.printer_id, EnergyBinding.publication_s).where(
                    col(EnergyBinding.printer_id).in_(targets),
                    col(EnergyBinding.ended_at).is_(None),
                )
            ).all()
        )
        if targets
        else {}
    )
    now = utcnow()
    for identity, printer_id in printers.items():
        work = existing.get(identity)
        if work is None:
            work = AttemptSettlement(attempt_id=identity)
            session.add(work)
        delay = min(600, max(120, 2 * periods.get(printer_id, 0)))
        work.due_at = now + timedelta(seconds=delay)
        work.error_code = None
    nudge_after_commit(session, KIND)


def request_history(session: Session, attempt_ids: set[int]) -> None:
    """One indexed lookup per history page. No network samples are backdated."""
    if not attempt_ids:
        return
    from itertools import batched

    from sqlalchemy import insert, update

    record_cost_changes(session, AnalyticsFactKind.COST_ATTEMPT, attempt_ids)
    now = utcnow()
    for batch in batched(sorted(attempt_ids), 500, strict=False):
        present = set(
            session.exec(
                select(AttemptSettlement.attempt_id).where(
                    col(AttemptSettlement.attempt_id).in_(batch)
                )
            ).all()
        )
        if present:
            session.execute(
                update(AttemptSettlement)
                .where(col(AttemptSettlement.attempt_id).in_(present))
                .values(due_at=now, error_code=None)
            )
        missing = [
            {"attempt_id": identity, "due_at": now}
            for identity in batch
            if identity not in present
        ]
        if missing:
            session.execute(insert(AttemptSettlement), missing)
    nudge_after_commit(session, KIND)


class SettlementSource:
    @staticmethod
    def _waiting():
        claimed = (
            select(col(Job.id))
            .where(
                Job.kind == KIND,
                col(Job.state).in_(ACTIVE_JOB_STATES),
                col(Job.subject_key)
                == PREFIX + cast(col(AttemptSettlement.attempt_id), String),
            )
            .exists()
        )
        return select(AttemptSettlement.attempt_id).where(
            col(AttemptSettlement.due_at).is_not(None), ~claimed
        )

    def pending(self, session: Session, *, now: datetime, limit: int) -> list[WorkItem]:
        if limit <= 0:
            return []
        rows = session.exec(
            self._waiting()
            .where(col(AttemptSettlement.due_at) <= now)
            .order_by(col(AttemptSettlement.due_at), col(AttemptSettlement.attempt_id))
            .limit(limit)
        )
        return [WorkItem(subject_key=f"{PREFIX}{identity}") for identity in rows]

    def next_due(self, session: Session, *, now: datetime) -> datetime | None:
        due = session.exec(
            select(func.min(AttemptSettlement.due_at)).where(
                col(AttemptSettlement.due_at) > now
            )
        ).one()
        return ensure_utc(due) if due else None


def _identity(subject: str) -> int:
    if not subject.startswith(PREFIX):
        raise ValueError("invalid_attempt_subject")
    return int(subject[len(PREFIX) :])


def cancel(session: Session, subject: str) -> None:
    row = session.get(AttemptSettlement, _identity(subject))
    if row:
        row.due_at = None


def _failed(session: Session, subject: str, _error: str) -> None:
    row = session.get(AttemptSettlement, _identity(subject))
    if row:
        row.due_at = None
        row.error_code = "reconciliation_failed"


def _retry(session: Session, subject: str) -> bool:
    row = session.get(AttemptSettlement, _identity(subject))
    if row is None:
        return False
    row.due_at = utcnow()
    row.error_code = None
    return True


def settle(session: Session, attempt_id: int) -> None:
    begin_write(session, immediate=True)
    attempt = attempt_receipts.execution(session, attempt_id, lock=True)
    work = session.get(
        AttemptSettlement, attempt_id, with_for_update=True, populate_existing=True
    )
    if work is None or work.due_at is None or ensure_utc(work.due_at) > utcnow():
        return
    prior = attempt_receipts.latest(session, attempt_id)
    result = attempt_receipts.preview(session, attempt, refresh=True)
    work.due_at = None
    work.error_code = None
    # A previous proposal may no longer differ from the issued receipt.
    work.proposal = None
    if prior and (prior.energy, prior.breakdown, prior.missing, prior.estimated) == (
        result.energy,
        result.breakdown,
        result.missing,
        result.estimated,
    ):
        return
    if prior and prior.state != ReceiptState.PROVISIONAL:
        # Keep the issued receipt immutable until a person accepts a correction.
        work.proposal = result.model_dump(mode="json")
        return
    attempt_receipts.persist(
        session,
        result,
        prior,
        actor_id=None,
        key=f"automatic-{result.version + 1}",
        digest=result.preview_hash,
        reason=None,
    )


def _step(ctx: JobContext) -> None:
    if ctx.cancelled():
        return
    with get_session_factory().scoped_session() as session:
        settle(session, _identity(ctx.subject_key))
        session.commit()


def definition() -> JobDefinition:
    return JobDefinition(
        name=KIND,
        lane=LaneName.MAINTENANCE,
        steps=(Step(f"{KIND.value}.reconcile", _step),),
        source=SettlementSource(),
        label="Print cost reconciliation",
        cancel=cancel,
        retry=_retry,
        on_failure=_failed,
    )
