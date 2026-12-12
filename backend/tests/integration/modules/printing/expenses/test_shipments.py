"""Shipment lifecycle against persisted manufacturing and ordinal claims."""

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app.core.errors import OperationError
from app.db.models import User
from app.db.models.cost_lots import CostLot
from app.db.models.shipments import ShipmentAction, ShipmentState
from app.modules.printing.expenses import shipments
from app.schemas.shipments import (
    Replacement,
    ReplaceShipment,
    ShipmentAllocation,
    ShipmentVersion,
)
from tests.factories.shipment_lots import (
    MakeClosedLot,
    advance,
    confirmation,
    create_shipment,
    draft_for,
)
from tests.factories.shipment_lots import admin as admin
from tests.factories.shipment_lots import make_closed_lot as make_closed_lot


class TestShipments:
    def test_split_shipments_keep_original_lot_shares(
        self, db_session: Session, admin: User, make_closed_lot: MakeClosedLot
    ) -> None:
        lot_id = make_closed_lot("EUR", 3, 10_000_000)
        first = create_shipment(db_session, admin, draft_for(lot_id, 2), "first")
        second = create_shipment(db_session, admin, draft_for(lot_id, 1), "second")
        for shipment in (first, second):
            advance(db_session, admin, ShipmentAction.RESERVE, shipment.id)
        dispatched = [
            advance(db_session, admin, ShipmentAction.DISPATCH, shipment.id)
            for shipment in (second, first)
        ]
        assert [
            row.receipt.allocation.manufacturing.minor_units
            for row in dispatched
            if row.receipt
        ] == [333, 667]
        assert shipments.availability(db_session, admin, lot_id).committed == 3
        lot = db_session.get(CostLot, lot_id)
        assert lot is not None
        assert (lot.accepted_units, lot.total_micros, lot.version) == (3, 10_000_000, 3)

    def test_cancel_twice_releases_stock_once(
        self, db_session: Session, admin: User, make_closed_lot: MakeClosedLot
    ) -> None:
        lot_id = make_closed_lot("EUR", 2, 1_000_000)
        row = create_shipment(db_session, admin, draft_for(lot_id, 1))
        row = advance(db_session, admin, ShipmentAction.RESERVE, row.id)
        caller_version = ShipmentVersion(version=row.version)
        cancelled = shipments.execute(
            db_session, admin, ShipmentAction.CANCEL, row.id, caller_version, "cancel"
        )
        replay = shipments.execute(
            db_session, admin, ShipmentAction.CANCEL, row.id, caller_version, "cancel"
        )
        repeat = shipments.execute(
            db_session,
            admin,
            ShipmentAction.CANCEL,
            row.id,
            ShipmentVersion(version=cancelled.version),
            "cancel-again",
        )
        assert replay == repeat == cancelled
        assert cancelled.state == ShipmentState.CANCELLED
        assert cancelled.version == row.version + 1
        assert shipments.availability(db_session, admin, lot_id).free == 2
        assert len(shipments.history(db_session, admin, row.id, 0, 50).items) == 3

    def test_replacement_is_atomic_when_stock_changes_after_preview(
        self, db_session: Session, admin: User, make_closed_lot: MakeClosedLot
    ) -> None:
        original = make_closed_lot("EUR", 2, 1_000_000)
        target = make_closed_lot("EUR", 2, 3_000_000)
        first = create_shipment(db_session, admin, draft_for(original, 1), "first")
        first = advance(db_session, admin, ShipmentAction.RESERVE, first.id)
        replacement = Replacement(
            kind="replace", reason="Wrong lot", draft=draft_for(target, 2)
        )
        review = shipments.preview(db_session, admin, first.id, replacement)
        command = ReplaceShipment(
            **replacement.model_dump(),
            version=review.version,
            preview_hash=review.preview_hash,
        )
        second = create_shipment(db_session, admin, draft_for(target, 1), "second")
        advance(db_session, admin, ShipmentAction.RESERVE, second.id)
        with pytest.raises(
            OperationError, match="shipment_insufficient_stock"
        ) as error:
            shipments.execute(
                db_session, admin, ShipmentAction.REPLACE, first.id, command, "replace"
            )
        assert error.value.capacity is not None
        assert error.value.capacity["free"] == 1
        assert shipments.get(db_session, admin, first.id) == first
        assert shipments.availability(db_session, admin, original).reserved == 1

    def test_replacement_releases_old_claims_in_same_revision(
        self, db_session: Session, admin: User, make_closed_lot: MakeClosedLot
    ) -> None:
        first_lot = make_closed_lot("EUR", 2, 1_000_000)
        second_lot = make_closed_lot("EUR", 2, 3_000_000)
        row = create_shipment(db_session, admin, draft_for(first_lot, 1))
        original = advance(db_session, admin, ShipmentAction.RESERVE, row.id)
        replacement = Replacement(
            kind="replace", reason="Wrong lot", draft=draft_for(second_lot, 2)
        )
        review = shipments.preview(db_session, admin, row.id, replacement)
        command = ReplaceShipment(
            **replacement.model_dump(),
            version=review.version,
            preview_hash=review.preview_hash,
        )
        revised = shipments.execute(
            db_session, admin, ShipmentAction.REPLACE, row.id, command, "replace"
        )
        assert revised.receipt is not None
        assert revised.receipt.allocation.manufacturing.minor_units == 300
        assert shipments.availability(db_session, admin, first_lot).reserved == 0
        assert shipments.availability(db_session, admin, second_lot).reserved == 2
        history = shipments.history(db_session, admin, row.id, 0, 50)
        assert history.items[-2:] == [original, revised]

    def test_fresh_reserve_command_cannot_reserve_twice(
        self, db_session: Session, admin: User, make_closed_lot: MakeClosedLot
    ) -> None:
        lot_id = make_closed_lot("EUR", 1, 1_000_000)
        row = create_shipment(db_session, admin, draft_for(lot_id, 1))
        advance(db_session, admin, ShipmentAction.RESERVE, row.id)
        with pytest.raises(OperationError, match="shipment_invalid_state"):
            shipments.execute(
                db_session,
                admin,
                ShipmentAction.RESERVE,
                row.id,
                confirmation(db_session, admin, row.id),
                "second-reserve",
            )
        assert shipments.availability(db_session, admin, lot_id).reserved == 1

    def test_stale_preview_cannot_ship_a_different_position(
        self, db_session: Session, admin: User, make_closed_lot: MakeClosedLot
    ) -> None:
        lot_id = make_closed_lot("EUR", 2, 1_000_000)
        first = create_shipment(db_session, admin, draft_for(lot_id, 1), "first")
        stale = confirmation(db_session, admin, first.id)
        other = create_shipment(db_session, admin, draft_for(lot_id, 1), "other")
        advance(db_session, admin, ShipmentAction.RESERVE, other.id)
        with pytest.raises(OperationError, match="shipment_preview_changed"):
            shipments.execute(
                db_session, admin, ShipmentAction.RESERVE, first.id, stale, "reserve"
            )
        assert shipments.get(db_session, admin, first.id) == first
        fresh = shipments.preview(db_session, admin, first.id)
        assert isinstance(fresh.effect, ShipmentAllocation)
        assert fresh.effect.positions[0].start == 2

    def test_replacement_rolls_back_after_claims_are_written(
        self, db_session: Session, admin: User, make_closed_lot: MakeClosedLot
    ) -> None:
        original = make_closed_lot("EUR", 1, 1_000_000)
        target = make_closed_lot("EUR", 1, 3_000_000)
        row = create_shipment(db_session, admin, draft_for(original, 1))
        row = advance(db_session, admin, ShipmentAction.RESERVE, row.id)
        replacement = Replacement(
            kind="replace", reason="Wrong lot", draft=draft_for(target, 1)
        )
        review = shipments.preview(db_session, admin, row.id, replacement)
        command = ReplaceShipment(
            **replacement.model_dump(),
            version=review.version,
            preview_hash=review.preview_hash,
        )
        # Force the DB to reject the immutable revision after the command flushes
        # the superseded claim, its replacement and the owner version.
        db_session.connection().exec_driver_sql(
            """
            CREATE TEMP TRIGGER fail_shipment_revision
            BEFORE INSERT ON shipment_revisions WHEN NEW.operation = 'replace'
            BEGIN SELECT RAISE(ABORT, 'test revision failure'); END
        """
        )
        db_session.commit()
        try:
            with pytest.raises(IntegrityError, match="test revision failure"):
                shipments.execute(
                    db_session,
                    admin,
                    ShipmentAction.REPLACE,
                    row.id,
                    command,
                    "replace",
                )
        finally:
            db_session.connection().exec_driver_sql(
                "DROP TRIGGER fail_shipment_revision"
            )
            db_session.commit()

        assert shipments.get(db_session, admin, row.id) == row
        assert shipments.availability(db_session, admin, original).reserved == 1
        assert shipments.availability(db_session, admin, target).free == 1
        retry = shipments.execute(
            db_session, admin, ShipmentAction.REPLACE, row.id, command, "replace"
        )
        assert retry.version == row.version + 1
