"""One bounded upgrade pass over legacy jobs. No attempt is inferred from queue admission."""

from datetime import datetime

from sqlalchemy import func
from sqlmodel import Session, col, select

from app.db.models import (
    ACTIVE_JOB_STATES,
    Job,
    JobKind,
    LaneName,
    Printer,
    PrinterProvider,
    PrintJob,
    PrintJobState,
)
from app.db.models.attempt_receipts import AttemptBackfill
from app.db.models.production_attempts import ProductionAttempt
from app.db.scopes import live
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.administration.audit import insert_audited_rows
from app.modules.printing import production_attempts
from app.modules.printing.expenses import jobs as settlement_jobs
from app.modules.printing.sent_files import prints_among
from app.modules.work.contracts import JobContext, JobDefinition, Step, WorkItem

KIND = JobKind.PRINTING_BACKFILL
SUBJECT = "attempts/legacy"


def _cursor(session: Session) -> AttemptBackfill:
    begin_write(session, immediate=True)
    row = session.get(AttemptBackfill, 1, with_for_update=True, populate_existing=True)
    if row is None:
        row = AttemptBackfill(
            ceiling=session.exec(select(func.max(PrintJob.id))).one() or 0
        )
        session.add(row)
        session.flush()
    return row


def advance(session: Session, *, limit: int = 100) -> int:
    cursor = _cursor(session)
    if cursor.paused or cursor.cursor >= cursor.ceiling:
        return 0
    # Page jobs first so a long tail of skipped legacy queue rows is bounded.
    page = session.exec(
        select(PrintJob)
        .where(
            col(PrintJob.id) > cursor.cursor,
            col(PrintJob.id) <= cursor.ceiling,
            live(PrintJob),
        )
        .order_by(col(PrintJob.id))
        .limit(limit)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    ids = [row.id for row in page if row.id is not None]
    existing = set(
        session.exec(
            select(ProductionAttempt.job_id).where(
                col(ProductionAttempt.job_id).in_(ids)
            )
        ).all()
    )
    providers = dict(
        session.exec(
            select(Printer.id, Printer.provider).where(
                col(Printer.id).in_(
                    {row.printer_id for row in page if row.printer_id is not None}
                ),
                live(Printer),
            )
        ).all()
    )
    prints = prints_among(session, ids)
    created = []
    for job in page:
        if (
            job.id in existing
            or job.state not in production_attempts.TERMINAL
            or job.error == "operator_confirmed_not_printed"
        ):
            continue
        if not (
            job.started_at
            or job.provider_started_at
            or job.source in {"manual", "printer_history"}
            or (job.state == PrintJobState.COMPLETED and job.id in prints)
        ):
            continue
        attempt = production_attempts.historical_attempt(
            job,
            PrinterProvider(providers[job.printer_id])
            if job.printer_id in providers
            else None,
        )
        created.append(attempt)
    identities = insert_audited_rows(session, created, ProductionAttempt.job_id)
    settlement_jobs.request_history(session, set(identities.values()))
    cursor.cursor = ids[-1] if len(ids) == limit else cursor.ceiling
    cursor.linked += len(identities)
    return len(identities)


class BackfillSource:
    def pending(self, session: Session, *, now: datetime, limit: int) -> list[WorkItem]:
        if limit <= 0:
            return []
        cursor = session.get(AttemptBackfill, 1)
        if cursor and (cursor.paused or cursor.cursor >= cursor.ceiling):
            return []
        if (
            cursor is None
            and session.exec(select(PrintJob.id).limit(1)).first() is None
        ):
            return []
        if session.exec(
            select(Job.id)
            .where(Job.kind == KIND, col(Job.state).in_(ACTIVE_JOB_STATES))
            .limit(1)
        ).first():
            return []
        return [WorkItem(subject_key=SUBJECT)]

    def next_due(self, session: Session, *, now: datetime) -> None:
        return None


def _step(ctx: JobContext) -> None:
    if ctx.cancelled():
        return
    with get_session_factory().scoped_session() as session:
        advance(session)
        session.flush()
        cursor = _cursor(session)
        result = {
            "through": cursor.cursor,
            "linked": cursor.linked,
            "ceiling": cursor.ceiling,
        }
        session.commit()
    ctx.update(result=result)


def _pause(session: Session, _subject: str) -> None:
    _cursor(session).paused = True


def _retry(session: Session, _subject: str) -> bool:
    cursor = _cursor(session)
    cursor.paused = False
    return cursor.cursor < cursor.ceiling


def definition() -> JobDefinition:
    return JobDefinition(
        name=KIND,
        lane=LaneName.MAINTENANCE,
        steps=(Step(f"{KIND.value}.page", _step),),
        source=BackfillSource(),
        label="Recover physical print history",
        cancel=_pause,
        retry=_retry,
        on_failure=lambda session, subject, _error: _pause(session, subject),
    )
