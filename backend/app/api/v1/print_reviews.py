"""Say whether a completed print came out well."""

from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlmodel import Session

from app.core.security import require_user
from app.db.models import PrintVerdict, User
from app.db.session import get_session
from app.modules.printing import print_reviews
from app.schemas.print_reviews import BadPrint, PrintReviewRead, PrintReviewWrite

router = APIRouter(prefix="/print-jobs/{job_id}/review", tags=["print reviews"])
UserDep = Annotated[User, Depends(require_user)]
SessionDep = Annotated[Session, Depends(get_session)]


@router.put("", summary="Say whether a completed print came out well")
def set_print_review(
    job_id: int, payload: PrintReviewWrite, user: UserDep, session: SessionDep
) -> PrintReviewRead:
    return print_reviews.set_review(
        session,
        user,
        job_id,
        PrintVerdict(payload.verdict),
        payload.failure_category if isinstance(payload, BadPrint) else None,
    )


@router.delete(
    "",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove the verdict of a print",
)
def clear_print_review(job_id: int, user: UserDep, session: SessionDep) -> None:
    print_reviews.clear_review(session, user, job_id)
