"""Competing writers must see inventory committed by the preceding writer."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from app.core.errors import OperationError
from app.db.models import User
from app.db.models.shipments import ShipmentAction
from app.db.session import _set_sqlite_pragmas
from app.db.url import normalize_database_url
from app.modules.printing.expenses import shipments
from tests.containers import fresh_postgres_database
from tests.factories import build_user
from tests.factories.shipment_lots import (
    MakeClosedLot,
    advance,
    confirmation,
    create_shipment,
    draft_for,
    persist_closed_lot,
)
from tests.factories.shipment_lots import (
    admin as admin,
)
from tests.factories.shipment_lots import (
    make_closed_lot as make_closed_lot,
)


class TestShipmentInventory:
    @pytest.mark.parametrize(
        "backend", ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)]
    )
    def test_two_admins_cannot_reserve_last_position(
        self, tmp_path: Path, backend: str
    ) -> None:
        url = (
            fresh_postgres_database("shipment_inventory")
            if backend == "postgres"
            else f"sqlite:///{tmp_path / 'inventory.sqlite3'}"
        )
        engine = create_engine(normalize_database_url(url))
        if backend == "sqlite":
            event.listen(engine, "connect", _set_sqlite_pragmas)
        try:
            SQLModel.metadata.create_all(engine)
            with Session(engine) as session:
                admins = [build_user(session, superuser=True) for _ in range(2)]
                first, second = [admin.id for admin in admins]
                assert first is not None and second is not None
                lot_id = persist_closed_lot(session, "EUR", 1, 2_000_000)
                session.commit()
                rows = [
                    create_shipment(session, admin, draft_for(lot_id, 1))
                    for admin in admins
                ]
            ready = Barrier(2, timeout=10)

            def compete(actor_id: int, shipment_id: int) -> str:
                with Session(engine) as session:
                    actor = session.get(User, actor_id)
                    assert actor is not None
                    command = confirmation(session, actor, shipment_id)
                    ready.wait()
                    try:
                        row = shipments.execute(
                            session,
                            actor,
                            ShipmentAction.RESERVE,
                            shipment_id,
                            command,
                            "reserve",
                        )
                    except OperationError as error:
                        assert error.capacity is not None
                        assert error.capacity["free"] == 0
                        return error.code
                    return row.state.value

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(
                    pool.map(compete, (first, second), [row.id for row in rows])
                )
            assert sorted(outcomes) == ["reserved", "shipment_insufficient_stock"]

            with Session(engine) as session:
                actor = session.get(User, first)
                assert actor is not None
                stock = shipments.availability(session, actor, lot_id)
                assert (stock.reserved, stock.committed, stock.free) == (1, 1, 0)
        finally:
            engine.dispose()

    def test_large_reservation_stays_compact(
        self,
        db_session: Session,
        admin: User,
        make_closed_lot: MakeClosedLot,
    ) -> None:
        quantity = 10**12
        lot_id = make_closed_lot("EUR", quantity, 10_000_000)
        row = create_shipment(db_session, admin, draft_for(lot_id, quantity))
        reserved = advance(db_session, admin, ShipmentAction.RESERVE, row.id)
        assert reserved.receipt is not None
        positions = reserved.receipt.allocation.positions
        assert [(p.start, p.end) for p in positions] == [(1, quantity + 1)]
        assert shipments.availability(db_session, admin, lot_id).reserved == quantity
