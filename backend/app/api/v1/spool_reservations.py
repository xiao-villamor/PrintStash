"""Administrative HTTP access to the Spoolman reservation planner."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from sqlmodel import Session

from app.api.edit_preconditions import edit_precondition
from app.core.errors import ErrorKind, OperationError
from app.core.security import (
    get_token_payload,
    is_library_credential,
    require_superuser,
)
from app.db.models import User
from app.db.session import get_session
from app.modules.printing import reservation_review
from app.modules.printing import spool_reservations as stock
from app.modules.printing.dispatch_wake import wake_dispatch
from app.schemas.editing import EditPrecondition
from app.schemas.spool_reservations import (
    AttemptAccountingDecision,
    AttemptAccountingReceipt,
    HeldPlanDecision,
    HeldPlanReceipt,
    MarginRead,
    MeasuredTools,
    QueueReview,
    ReservationPreview,
    ReservationPreviewRequest,
    SaveMargin,
)


def require_reservation_admin(
    user: Annotated[User, Depends(require_superuser)],
    payload: Annotated[dict | None, Depends(get_token_payload)],
) -> stock.StockActor:
    if (
        is_library_credential(payload)
        or payload is None
        or payload.get("scope") != "admin"
    ):
        raise OperationError("admin_required", kind=ErrorKind.FORBIDDEN)
    assert user.id is not None
    return stock.StockActor(user.id, user.auth_version)


def _disable_cache(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/spoolman/reservations",
    tags=["spoolman"],
    dependencies=[Depends(require_reservation_admin), Depends(_disable_cache)],
)

Admin = Annotated[stock.StockActor, Depends(require_reservation_admin)]
Database = Annotated[Session, Depends(get_session)]
Conditional = Annotated[EditPrecondition, Depends(edit_precondition)]
ResourceId = Annotated[int, Path(gt=0, le=2**31 - 1)]


@router.post("/preview")
async def preview(
    request: Request, draft: ReservationPreviewRequest, actor: Admin, session: Database
) -> ReservationPreview:
    return await reservation_review.preview(
        session,
        actor,
        draft,
        capabilities=request.app.state.printer_provider_registry.capabilities,
    )


@router.get("/queue")
async def queue_review(
    actor: Admin,
    session: Database,
    job_id: Annotated[int | None, Query(gt=0, le=2**31 - 1)] = None,
    printer_id: Annotated[int | None, Query(gt=0, le=2**31 - 1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> QueueReview:
    return await reservation_review.queue_review(
        session, actor, job_id=job_id, printer_id=printer_id, limit=limit, offset=offset
    )


@router.put("/margin")
def save_margin(
    body: SaveMargin,
    response: Response,
    actor: Admin,
    session: Database,
    precondition: Conditional,
) -> MarginRead:
    result = reservation_review.save_margin(session, actor, body, precondition)
    response.headers["ETag"] = result.etag
    return result


@router.post("/queue/{job_id}/decision")
async def decide_held_plan(
    job_id: ResourceId,
    body: HeldPlanDecision,
    response: Response,
    actor: Admin,
    session: Database,
    precondition: Conditional,
) -> HeldPlanReceipt:
    result = await reservation_review.decide_held_plan(
        session, actor, job_id, body, precondition
    )
    response.headers["ETag"] = result.etag
    if not result.held:
        wake_dispatch()
    return result


@router.post("/attempts/{attempt_id}/accounting")
def account_attempt(
    attempt_id: ResourceId,
    body: AttemptAccountingDecision | MeasuredTools,
    response: Response,
    actor: Admin,
    session: Database,
    precondition: Conditional,
) -> AttemptAccountingReceipt:
    result = reservation_review.account_attempt(
        session, actor, attempt_id, body, precondition
    )
    response.headers["ETag"] = result.etag
    return result
