"""How each listed print of a printer came out: its photo and its verdict."""

from collections.abc import Collection

from sqlmodel import Session

from app.db.models import PrinterRole, PrintJob, User
from app.db.stored_ids import stored_id
from app.modules.identity import printer_rbac
from app.modules.printing import cameras, print_photos, print_reviews
from app.schemas.print_reviews import PrintReviewFields


class JobOutcomeFields(PrintReviewFields):
    finish_photo_id: int | None


def for_printer(
    session: Session,
    user: User,
    role: PrinterRole,
    printer_id: int,
    jobs: Collection[PrintJob],
) -> dict[int, JobOutcomeFields]:
    """The photo needs a camera grant; giving a verdict needs the print role."""
    states = {stored_id(job): job.state for job in jobs}
    photos = (
        print_photos.finish_photo_ids(session, states.keys())
        if cameras.can_view(session, user, printer_id)
        else {}
    )
    reviews = print_reviews.for_jobs(
        session,
        states,
        may_review=printer_rbac.role_allows(role, PrinterRole.PRINT),
    )
    return {
        job_id: {**reviews[job_id], "finish_photo_id": photos.get(job_id)}
        for job_id in states
    }
