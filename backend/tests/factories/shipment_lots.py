"""Shipment lots for persisted printing workflows."""

from collections.abc import Callable
from typing import TypeAlias

import pytest
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import User
from app.db.models.cost_lots import CostLot, LotState
from app.db.models.shipments import ShipmentAction
from app.modules.printing.expenses import shipments
from app.schemas.expenses import ShipmentDraft
from app.schemas.shipments import (
    ShipmentConfirmation,
    ShipmentRead,
)
from tests.factories import build_user

MakeClosedLot: TypeAlias = Callable[[str, int, int], int]


def persist_closed_lot(
    session: Session, currency: str, units: int, total_micros: int
) -> int:
    # Shipment inventory consumes the frozen financial fields of a closed lot.
    row = CostLot(
        reference=f"Closed {currency}",
        currency=currency,
        accepted_units=units,
        total_micros=total_micros,
        state=LotState.CLOSED,
        version=3,
        closed_at=utcnow(),
        confirmation={"accepted_units": units},
        receipt={"currency": currency, "accepted_units": units},
    )
    session.add(row)
    session.flush()
    assert row.id is not None
    return row.id


@pytest.fixture
def make_closed_lot(db_session: Session) -> MakeClosedLot:
    def make(currency: str, units: int, total_micros: int) -> int:
        lot_id = persist_closed_lot(db_session, currency, units, total_micros)
        db_session.commit()
        return lot_id

    return make


@pytest.fixture
def admin(db_session: Session) -> User:
    return build_user(db_session, superuser=True)


def draft_for(
    lot_id: int, quantity: int, currency: str = "EUR", **kwargs
) -> ShipmentDraft:
    return ShipmentDraft.model_validate(
        {
            "currency": currency,
            "items": [{"lot_id": lot_id, "quantity": quantity}],
            **kwargs,
        }
    )


def create_shipment(
    session: Session, actor: User, draft: ShipmentDraft, key: str = "create"
) -> ShipmentRead:
    return shipments.execute(session, actor, ShipmentAction.CREATE, None, draft, key)


def confirmation(
    session: Session, actor: User, shipment_id: int
) -> ShipmentConfirmation:
    preview = shipments.preview(session, actor, shipment_id)
    return ShipmentConfirmation(
        version=preview.version, preview_hash=preview.preview_hash
    )


def advance(
    session: Session, actor: User, action: ShipmentAction, shipment_id: int
) -> ShipmentRead:
    return shipments.execute(
        session,
        actor,
        action,
        shipment_id,
        confirmation(session, actor, shipment_id),
        action.value,
    )
