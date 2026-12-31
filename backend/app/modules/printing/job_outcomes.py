"""How each listed print of a printer went: its progress, photo and verdict."""

from collections.abc import Collection, Sequence

from sqlmodel import Session, col, select

from app.db.models import OperatorGateState, PrinterRole, PrintJob, User
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.identity import printer_rbac
from app.modules.printing import cameras, print_photos, print_reviews
from app.modules.printing.job_progress import shown_progress
from app.modules.printing.sent_files import prints_among
from app.schemas.print_reviews import PrintReviewFields


def reviews_with_release(
    session: Session, user: User, jobs: Collection[PrintJob]
) -> dict[int, PrintReviewFields]:
    """The verdict of each print; a queue asks for one only when it frees a bed."""
    reviews = print_reviews.for_jobs(
        session, {stored_id(j): print_reviews.Run.of(j) for j in jobs}
    )
    for job in jobs:
        if job.operator_gate_state is not OperatorGateState.PENDING:
            reviews[stored_id(job)]["can_review"] = False
    if not any(review["can_review"] for review in reviews.values()):
        return reviews
    printers = printer_rbac.accessible_printer_ids(session, user, PrinterRole.PRINT)
    for job in jobs:
        if job.printer_id not in printers:
            reviews[stored_id(job)]["can_review"] = False
    return reviews


class JobOutcomeFields(PrintReviewFields):
    finish_photo_id: int | None
    progress: float
    is_print: bool


def page_for_printer(
    session: Session, printer_id: int, *, job_id: int | None, offset: int, limit: int
) -> Sequence[PrintJob]:
    stmt = select(PrintJob).where(
        PrintJob.printer_id == printer_id,
        live(PrintJob),
    )
    if job_id is not None:
        stmt = stmt.where(PrintJob.id == job_id)
    return session.exec(
        stmt.order_by(col(PrintJob.created_at).desc(), col(PrintJob.id))
        .offset(offset)
        .limit(limit)
    ).all()


def for_printer(
    session: Session,
    user: User,
    role: PrinterRole,
    printer_id: int,
    jobs: Sequence[PrintJob],
) -> dict[int, JobOutcomeFields]:
    """The photo needs a camera grant; giving a verdict needs the print role."""
    runs = {stored_id(job): print_reviews.Run.of(job) for job in jobs}
    photos = (
        print_photos.finish_photo_ids(session, runs.keys())
        if cameras.can_view(session, user, printer_id)
        else {}
    )
    reviews = print_reviews.for_jobs(
        session,
        runs,
        may_review=printer_rbac.role_allows(role, PrinterRole.PRINT),
    )
    progress = shown_progress(session, jobs)
    printed = prints_among(session, runs.keys())
    return {
        job_id: {
            **reviews[job_id],
            "finish_photo_id": photos.get(job_id),
            "progress": progress[job_id],
            "is_print": job_id in printed,
        }
        for job_id in runs
    }
