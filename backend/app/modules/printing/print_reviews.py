"""Did a completed print come out well? One verdict per attempt.

The verdict is a person's; the printer's own state never changes. A bad print
counts as failed in Statistics and takes back a ``known_good`` that PrintStash
gave the revision for this print alone. A print that belongs to a multipart
build is not asked about twice: confirming its pieces records the verdict.
"""

from collections.abc import Collection, Mapping

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import (
    FailureCategory,
    MultipartBuildAttempt,
    PrinterRole,
    PrintJob,
    PrintJobState,
    PrintReview,
    PrintVerdict,
    User,
)
from app.db.scopes import live
from app.db.transactions import begin_write
from app.modules.administration.runtime_config import auto_mark_known_good_enabled
from app.modules.analytics.jobs import nudge_projection
from app.modules.identity import printer_rbac
from app.modules.printing import print_results
from app.modules.work import events
from app.schemas.print_reviews import PrintReviewFields, PrintReviewRead


def _in_builds(session: Session, job_ids: Collection[int]) -> set[int]:
    return {
        job_id
        for job_id in session.exec(
            select(MultipartBuildAttempt.job_id).where(
                col(MultipartBuildAttempt.job_id).in_(job_ids)
            )
        )
        if job_id is not None
    }


def for_jobs(
    session: Session, states: Mapping[int, PrintJobState], *, may_review: bool = True
) -> dict[int, PrintReviewFields]:
    """The verdict of each listed job, and whether the reader may give one."""
    completed = [
        job_id for job_id, state in states.items() if state is PrintJobState.COMPLETED
    ]
    reviews = (
        {
            review.job_id: PrintReviewRead.model_validate(review)
            for review in session.exec(
                select(PrintReview).where(col(PrintReview.job_id).in_(completed))
            )
        }
        if completed
        else {}
    )
    open_jobs = (
        set(completed) - _in_builds(session, completed)
        if completed and may_review
        else set()
    )
    return {
        job_id: {"review": reviews.get(job_id), "can_review": job_id in open_jobs}
        for job_id in states
    }


def _reviewable(session: Session, user: User, job_id: int) -> PrintJob:
    job = session.exec(
        select(PrintJob)
        .where(PrintJob.id == job_id, live(PrintJob))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if job is None:
        raise OperationError("print_job_not_found", kind=ErrorKind.NOT_FOUND)
    if job.printer_id is not None:
        role = printer_rbac.effective_printer_role(session, user, job.printer_id)
        if role is None:
            raise OperationError("print_job_not_found", kind=ErrorKind.NOT_FOUND)
        if not printer_rbac.role_allows(role, PrinterRole.PRINT):
            raise OperationError("printer_permission_denied", kind=ErrorKind.FORBIDDEN)
    elif not user.is_superuser:
        raise OperationError("print_job_not_found", kind=ErrorKind.NOT_FOUND)
    if job.state is not PrintJobState.COMPLETED:
        raise OperationError("review_requires_completed_print", kind=ErrorKind.CONFLICT)
    if _in_builds(session, [job_id]):
        raise OperationError("review_belongs_to_build", kind=ErrorKind.CONFLICT)
    return job


def _record(
    session: Session,
    user: User,
    job: PrintJob,
    verdict: PrintVerdict,
    category: FailureCategory | None,
) -> PrintReview:
    assert job.id is not None
    review = session.merge(
        PrintReview(
            job_id=job.id,
            verdict=verdict,
            failure_category=category,
            reviewed_by=user.id,
            reviewed_at=utcnow(),
        )
    )
    session.flush()
    if verdict is PrintVerdict.BAD:
        print_results.withdraw_promotion(session, job.file_id)
    elif auto_mark_known_good_enabled(session):
        print_results.promote(session, [job.file_id])
    return review


def published(model_id: int) -> None:
    """Refresh what shows the verdict. Call after commit."""
    nudge_projection()
    events.model_changed(model_id)


def set_review(
    session: Session,
    user: User,
    job_id: int,
    verdict: PrintVerdict,
    category: FailureCategory | None,
) -> PrintReviewRead:
    """Say how a completed print came out, replacing an earlier verdict."""
    begin_write(session, immediate=True)
    job = _reviewable(session, user, job_id)
    model_id = job.model_id
    review = PrintReviewRead.model_validate(
        _record(session, user, job, verdict, category)
    )
    session.commit()
    published(model_id)
    return review


def clear_review(session: Session, user: User, job_id: int) -> None:
    """Remove a verdict; a revision it had demoted counts the print again."""
    begin_write(session, immediate=True)
    job = _reviewable(session, user, job_id)
    model_id = job.model_id
    review = session.get(PrintReview, job_id)
    if review is None:
        session.rollback()
        return
    demoted = review.verdict is PrintVerdict.BAD
    session.delete(review)
    session.flush()
    if demoted and auto_mark_known_good_enabled(session):
        print_results.promote(session, [job.file_id])
    session.commit()
    published(model_id)


def record_build_result(
    session: Session, user: User, job: PrintJob, valid_units: int
) -> None:
    """Reuse the pieces confirmed in a build as the verdict of its print.

    Part of the transaction that confirms them. A print that gave at least one
    valid piece is good; one that gave none is bad.
    """
    if job.state is not PrintJobState.COMPLETED:
        return
    _record(
        session,
        user,
        job,
        PrintVerdict.GOOD if valid_units else PrintVerdict.BAD,
        None,
    )
