"""Revisions retain original shares and post exact independent credits."""

import pytest
from sqlmodel import Session

from app.core.errors import OperationError
from app.db.models import User
from app.db.models.shipments import ShipmentAction
from app.modules.printing.expenses import shipments
from app.schemas.shipments import (
    CreditEffect,
    CreditShipment,
    LineCredit,
    MonetaryCorrection,
    PhysicalReturn,
    ReturnEffect,
    ReturnShipment,
    ShipmentRange,
)
from tests.factories.shipment_lots import (
    MakeClosedLot,
    advance,
    create_shipment,
    draft_for,
)
from tests.factories.shipment_lots import (
    admin as admin,
)
from tests.factories.shipment_lots import (
    make_closed_lot as make_closed_lot,
)

POSTAGE = {
    "kind": "fixed",
    "category": "shipping",
    "label": "Postage",
    "amount": "5.01",
}
BOX = {"kind": "fixed", "category": "packaging", "label": "Box", "amount": "1.00"}


class TestShipmentReceipts:
    def test_only_reusable_returned_positions_reenter_stock(
        self, db_session: Session, admin: User, make_closed_lot: MakeClosedLot
    ) -> None:
        lot_id = make_closed_lot("EUR", 4, 10_010_000)
        row = create_shipment(db_session, admin, draft_for(lot_id, 4, lines=[POSTAGE]))
        advance(db_session, admin, ShipmentAction.RESERVE, row.id)
        dispatched = advance(db_session, admin, ShipmentAction.DISPATCH, row.id)
        request = PhysicalReturn(
            kind="return",
            reason="Two pieces returned",
            returned=(ShipmentRange(lot_id=lot_id, start=1, end=3),),
            restocked=(ShipmentRange(lot_id=lot_id, start=1, end=2),),
        )
        preview = shipments.preview(db_session, admin, row.id, request)
        assert shipments.availability(db_session, admin, lot_id).free == 0
        payload = ReturnShipment(
            **request.model_dump(),
            version=preview.version,
            preview_hash=preview.preview_hash,
        )
        returned = shipments.execute(
            db_session, admin, ShipmentAction.RETURN, row.id, payload, "return"
        )
        assert returned.receipt == dispatched.receipt
        assert isinstance(returned.change.adjustment, ReturnEffect)
        assert returned.credited_minor_units == 0
        stock = shipments.availability(db_session, admin, lot_id)
        assert (
            stock.free,
            stock.shipped,
            stock.returned_unusable,
            stock.committed,
        ) == (
            1,
            2,
            1,
            3,
        )

        another = create_shipment(db_session, admin, draft_for(lot_id, 1), "reship")
        reship = advance(db_session, admin, ShipmentAction.RESERVE, another.id)
        assert reship.receipt is not None
        allocation = reship.receipt.allocation
        assert allocation.positions == (ShipmentRange(lot_id=lot_id, start=1, end=2),)
        assert allocation.manufacturing.minor_units == 251
        assert allocation.lines == ()
        with pytest.raises(OperationError, match="shipment_invalid_return"):
            shipments.preview(db_session, admin, row.id, request)

    def test_overcredit_rolls_back_entire_command(
        self, db_session: Session, admin: User, make_closed_lot: MakeClosedLot
    ) -> None:
        lot_id = make_closed_lot("EUR", 2, 4_000_000)
        row = create_shipment(
            db_session, admin, draft_for(lot_id, 2, lines=[BOX, POSTAGE])
        )
        advance(db_session, admin, ShipmentAction.RESERVE, row.id)
        dispatched = advance(db_session, admin, ShipmentAction.DISPATCH, row.id)
        selected = (ShipmentRange(lot_id=lot_id, start=1, end=2),)
        valid = MonetaryCorrection(
            kind="credit",
            reason="Correction",
            credits=(
                LineCredit.model_validate(
                    {"line_id": 1, "positions": selected, "amount": "0.30"}
                ),
            ),
        )
        preview = shipments.preview(db_session, admin, row.id, valid)
        excessive = LineCredit.model_validate(
            {"line_id": 2, "positions": selected, "amount": "2.52"}
        )
        payload = CreditShipment(
            kind=valid.kind,
            reason=valid.reason,
            credits=(*valid.credits, excessive),
            version=preview.version,
            preview_hash=preview.preview_hash,
        )
        with pytest.raises(OperationError, match="shipment_invalid_credit"):
            shipments.execute(
                db_session, admin, ShipmentAction.CREDIT, row.id, payload, "credit"
            )
        assert shipments.get(db_session, admin, row.id) == dispatched
        assert len(shipments.history(db_session, admin, row.id, 0, 50).items) == 3

        valid_payload = CreditShipment(
            **valid.model_dump(),
            version=preview.version,
            preview_hash=preview.preview_hash,
        )
        credited = shipments.execute(
            db_session, admin, ShipmentAction.CREDIT, row.id, valid_payload, "credit"
        )
        assert credited.receipt == dispatched.receipt
        assert credited.credited_minor_units == 30
        rest = MonetaryCorrection(
            kind="credit",
            reason="Remainder",
            credits=(LineCredit(line_id=1, positions=selected),),
        )
        preview = shipments.preview(db_session, admin, row.id, rest)
        assert isinstance(preview.effect, CreditEffect)
        assert preview.effect.credits[0].allocation.minor_units == -20
        rest_payload = CreditShipment(
            **rest.model_dump(),
            version=preview.version,
            preview_hash=preview.preview_hash,
        )
        final = shipments.execute(
            db_session, admin, ShipmentAction.CREDIT, row.id, rest_payload, "rest"
        )
        assert final.credited_minor_units == 50
        with pytest.raises(OperationError, match="shipment_credit_exhausted"):
            shipments.preview(db_session, admin, row.id, rest)

    @pytest.mark.parametrize(
        ("currency", "exponent", "micros", "expense", "manufacturing", "posted"),
        [
            ("EUR", 2, 10_000_000, "5.005", 1000, 501),
            ("JPY", 0, 10_000_000, "5.5", 10, 6),
            ("KWD", 3, 10_000, "0.0055", 10, 6),
        ],
    )
    def test_posted_shares_conserve_currency_totals(
        self,
        db_session: Session,
        admin: User,
        make_closed_lot: MakeClosedLot,
        currency: str,
        exponent: int,
        micros: int,
        expense: str,
        manufacturing: int,
        posted: int,
    ) -> None:
        lot_id = make_closed_lot(currency, 7, micros)
        row = create_shipment(
            db_session,
            admin,
            draft_for(lot_id, 7, currency, lines=[POSTAGE | {"amount": expense}]),
        )
        advance(db_session, admin, ShipmentAction.RESERVE, row.id)
        dispatched = advance(db_session, admin, ShipmentAction.DISPATCH, row.id)
        assert dispatched.receipt is not None
        allocation = dispatched.receipt.allocation
        assert allocation.currency_exponent == exponent
        for part, expected in (
            (allocation.manufacturing, manufacturing),
            (allocation.lines[0].allocation, posted),
        ):
            shares = [p.minor_units_per_position for p in part.positions]
            assert max(shares) - min(shares) <= 1
            assert (
                sum(p.quantity * p.minor_units_per_position for p in part.positions)
                == expected
            )
            assert part.minor_units == expected
        assert allocation.total_minor_units == manufacturing + posted
