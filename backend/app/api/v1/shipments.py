"""Administrative shipment routes."""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, Path, Query
from sqlmodel import Session

from app.core.security import require_auth, require_user
from app.db.models import User
from app.db.models.shipments import ShipmentAction
from app.db.session import get_session
from app.modules.printing.expenses import shipments
from app.schemas.expenses import ShipmentDraft
from app.schemas.shipments import (
    Correction,
    LotAvailability,
    PreviewRequest,
    ReplaceShipment,
    ReturnShipment,
    ShipmentConfirmation,
    ShipmentHistory,
    ShipmentPage,
    ShipmentPatch,
    ShipmentPreview,
    ShipmentRead,
    ShipmentVersion,
)

router = APIRouter(prefix="/shipments", tags=["shipments"])

Actor = Annotated[User, Depends(require_user)]
Database = Annotated[Session, Depends(get_session)]
ShipmentId = Annotated[int, Path(gt=0, le=2**31 - 1)]
CommandKey = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"^[!-~]+$"),
]
Cursor = Annotated[int, Query(ge=0, le=2**31 - 1)]
Limit = Annotated[int, Query(ge=1, le=100)]


@router.get("")
def list_shipments(
    actor: Actor, session: Database, cursor: Cursor = 0, limit: Limit = 50
) -> ShipmentPage:
    return shipments.page(session, actor, cursor, limit)


@router.get("/availability")
def shipment_availability(
    lot_id: Annotated[int, Query(gt=0, le=2**31 - 1)], actor: Actor, session: Database
) -> LotAvailability:
    return shipments.availability(session, actor, lot_id)


@router.get("/{shipment_id}")
def get_shipment(
    shipment_id: ShipmentId, actor: Actor, session: Database
) -> ShipmentRead:
    return shipments.get(session, actor, shipment_id)


@router.get("/{shipment_id}/history")
def shipment_history(
    shipment_id: ShipmentId,
    actor: Actor,
    session: Database,
    cursor: Cursor = 0,
    limit: Limit = 50,
) -> ShipmentHistory:
    return shipments.history(session, actor, shipment_id, cursor, limit)


@router.post("", status_code=201, dependencies=[Depends(require_auth)])
def create_shipment(
    payload: ShipmentDraft, key: CommandKey, actor: Actor, session: Database
) -> ShipmentRead:
    return shipments.execute(session, actor, ShipmentAction.CREATE, None, payload, key)


@router.patch("/{shipment_id}", dependencies=[Depends(require_auth)])
def patch_shipment(
    shipment_id: ShipmentId,
    payload: ShipmentPatch,
    key: CommandKey,
    actor: Actor,
    session: Database,
) -> ShipmentRead:
    return shipments.execute(
        session, actor, ShipmentAction.PATCH, shipment_id, payload, key
    )


@router.post("/{shipment_id}/preview")
def preview_shipment(
    shipment_id: ShipmentId,
    actor: Actor,
    session: Database,
    payload: Annotated[PreviewRequest | None, Body()] = None,
) -> ShipmentPreview:
    return shipments.preview(session, actor, shipment_id, payload)


@router.post("/{shipment_id}/reserve", dependencies=[Depends(require_auth)])
def reserve_shipment(
    shipment_id: ShipmentId,
    payload: ShipmentConfirmation,
    key: CommandKey,
    actor: Actor,
    session: Database,
) -> ShipmentRead:
    return shipments.execute(
        session, actor, ShipmentAction.RESERVE, shipment_id, payload, key
    )


@router.post("/{shipment_id}/dispatch", dependencies=[Depends(require_auth)])
def dispatch_shipment(
    shipment_id: ShipmentId,
    payload: ShipmentConfirmation,
    key: CommandKey,
    actor: Actor,
    session: Database,
) -> ShipmentRead:
    return shipments.execute(
        session, actor, ShipmentAction.DISPATCH, shipment_id, payload, key
    )


@router.post("/{shipment_id}/cancel", dependencies=[Depends(require_auth)])
def cancel_shipment(
    shipment_id: ShipmentId,
    payload: ShipmentVersion,
    key: CommandKey,
    actor: Actor,
    session: Database,
) -> ShipmentRead:
    return shipments.execute(
        session, actor, ShipmentAction.CANCEL, shipment_id, payload, key
    )


@router.post("/{shipment_id}/return", dependencies=[Depends(require_auth)])
def return_shipment(
    shipment_id: ShipmentId,
    payload: ReturnShipment,
    key: CommandKey,
    actor: Actor,
    session: Database,
) -> ShipmentRead:
    return shipments.execute(
        session, actor, ShipmentAction.RETURN, shipment_id, payload, key
    )


@router.post("/{shipment_id}/corrections", dependencies=[Depends(require_auth)])
def correct_shipment(
    shipment_id: ShipmentId,
    payload: Annotated[Correction, Body()],
    key: CommandKey,
    actor: Actor,
    session: Database,
) -> ShipmentRead:
    action = (
        ShipmentAction.REPLACE
        if isinstance(payload, ReplaceShipment)
        else ShipmentAction.CREDIT
    )
    return shipments.execute(session, actor, action, shipment_id, payload, key)
