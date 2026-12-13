"""Administrative manufacturing-cost lot routes."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Path, Query
from sqlmodel import Session

from app.core.security import require_auth, require_user
from app.db.models import User
from app.db.session import get_session
from app.modules.printing.expenses import lots
from app.schemas.cost_lots import (
    CandidatePage,
    LotClose,
    LotDraft,
    LotOutputConfirm,
    LotPage,
    LotPatch,
    LotPreview,
    LotRead,
    LotVersion,
)

router = APIRouter(prefix="/cost-lots", tags=["cost-lots"])

Actor = Annotated[User, Depends(require_user)]
Database = Annotated[Session, Depends(get_session)]
LotId = Annotated[int, Path(gt=0, le=2**31 - 1)]
CommandKey = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"^[!-~]+$"),
]


@router.get("")
def list_lots(
    actor: Actor,
    session: Database,
    cursor: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> LotPage:
    return lots.page(session, actor, cursor, limit)


@router.get("/candidates")
def list_candidates(
    actor: Actor,
    session: Database,
    cursor: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    q: Annotated[str | None, Query(max_length=128)] = None,
    lot_id: Annotated[int | None, Query(gt=0, le=2**31 - 1)] = None,
) -> CandidatePage:
    return lots.candidates(session, actor, cursor, limit, q, lot_id)


@router.get("/{lot_id}")
def get_lot(lot_id: LotId, actor: Actor, session: Database) -> LotRead:
    return lots.get(session, actor, lot_id)


@router.post("", status_code=201, dependencies=[Depends(require_auth)])
def create_lot(
    payload: LotDraft, key: CommandKey, actor: Actor, session: Database
) -> LotRead:
    return lots.create(session, actor, payload, key)


@router.patch("/{lot_id}", dependencies=[Depends(require_auth)])
def patch_lot(
    lot_id: LotId, payload: LotPatch, key: CommandKey, actor: Actor, session: Database
) -> LotRead:
    return lots.patch(session, actor, lot_id, payload, key)


@router.post("/{lot_id}/confirm-output", dependencies=[Depends(require_auth)])
def confirm_output(
    lot_id: LotId,
    payload: LotOutputConfirm,
    key: CommandKey,
    actor: Actor,
    session: Database,
) -> LotRead:
    return lots.confirm_output(session, actor, lot_id, payload, key)


@router.post("/{lot_id}/preview")
def preview_lot(lot_id: LotId, actor: Actor, session: Database) -> LotPreview:
    return lots.preview(session, actor, lot_id)


@router.post("/{lot_id}/close", dependencies=[Depends(require_auth)])
def close_lot(
    lot_id: LotId, payload: LotClose, key: CommandKey, actor: Actor, session: Database
) -> LotRead:
    return lots.close(session, actor, lot_id, payload, key)


@router.post("/{lot_id}/archive", dependencies=[Depends(require_auth)])
def archive_lot(
    lot_id: LotId, payload: LotVersion, key: CommandKey, actor: Actor, session: Database
) -> LotRead:
    return lots.archive(session, actor, lot_id, payload, key)
