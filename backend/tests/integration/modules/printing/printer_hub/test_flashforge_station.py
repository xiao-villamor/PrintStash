"""The hub records what a Flashforge printer says of its material station.

The same poll repeats every two seconds, so it may only write what changed, and
an answer without the station may not pass for an empty one.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from copy import deepcopy
from typing import Any

import httpx
import pytest
from printstash_core.printers.flashforge import FlashForgeClient
from printstash_core_testkit.mock_flashforge import create_app
from sqlmodel import Session

from app.db.models import Printer, PrinterProvider, PrinterStatus
from app.modules.printing.materials import read_material_state
from app.modules.printing.printer_hub import PrinterHub
from app.schemas.materials import MaterialSlotRead
from tests._statements import StatementLog
from tests.factories import build_material_slot, build_printer

Poll = Callable[..., None]


@pytest.fixture
def printer(db_session: Session) -> Printer:
    return build_printer(
        db_session,
        name="Workshop",
        provider=PrinterProvider.FLASHFORGE,
        status=PrinterStatus.READY,
    )


@pytest.fixture
def poll(hub: PrinterHub, printer: Printer) -> Poll:
    """Answer one poll of the same connection with the station reading ``changes``."""
    app, device = create_app("ad5x-station")
    reading = deepcopy(device.detail)
    client = FlashForgeClient(
        "http://printer.test:8898",
        serial=device.serial,
        check_code=device.check_code,
        transport=httpx.ASGITransport(app=app),
    )
    assert printer.id is not None
    printer_id = printer.id
    hub._status_connections[printer_id] = connection = object()

    def answer(**changes: object) -> None:
        device.detail = {**deepcopy(reading), **changes}

        async def deliver() -> None:
            reply = await client.query_status()
            await hub._handle_status(
                printer_id,
                reply["result"]["status"],
                provider=PrinterProvider.FLASHFORGE,
                connection=connection,
            )

        asyncio.run(deliver())

    return answer


def _recorded(session: Session, printer: Printer) -> list[MaterialSlotRead]:
    session.expire_all()
    assert printer.id is not None
    return read_material_state(session, printer.id).slots


def _facts(slot: MaterialSlotRead) -> tuple[Any, ...]:
    return (
        slot.slot_key,
        slot.source.value,
        slot.state.value,
        slot.presence_basis.value,
        slot.material_type,
        slot.color_hex,
        slot.stale,
    )


class TestFlashForgeStation:
    def test_records_each_slot(
        self, poll: Poll, printer: Printer, db_session: Session
    ) -> None:
        poll()

        shared = ("flashforge_station", "loaded", "unknown")
        assert [_facts(slot) for slot in _recorded(db_session, printer)] == [
            ("flashforge_station:0:1", *shared, "PLA", "#1F6FEB", False),
            ("flashforge_station:0:2", *shared, "PETG", "#E8590C", False),
            ("flashforge_station:0:3", *shared, "PLA", "#F1F3F5", False),
            ("flashforge_station:0:4", *shared, "TPU", "#2B8A3E", False),
        ]

    def test_an_answer_without_the_station_leaves_the_slots_stale(
        self, poll: Poll, printer: Printer, db_session: Session
    ) -> None:
        poll()

        poll(hasMatlStation=None, matlStationInfo=None)

        slots = _recorded(db_session, printer)
        assert [slot.stale for slot in slots] == [True] * 4

    def test_a_disconnected_station_leaves_no_slots(
        self, poll: Poll, printer: Printer, db_session: Session
    ) -> None:
        poll()

        poll(hasMatlStation=False)

        assert _recorded(db_session, printer) == []

    def test_leaves_the_operators_own_slots_alone(
        self, poll: Poll, printer: Printer, db_session: Session
    ) -> None:
        build_material_slot(db_session, printer, slot_key="shelf")

        poll(hasMatlStation=False)

        assert [slot.slot_key for slot in _recorded(db_session, printer)] == ["shelf"]

    def test_a_repeated_answer_records_nothing_new(
        self, poll: Poll, printer: Printer, db_session: Session
    ) -> None:
        poll()
        before = [slot.observed_at for slot in _recorded(db_session, printer)]

        poll()

        assert [slot.observed_at for slot in _recorded(db_session, printer)] == before

    def test_records_nothing_with_provider_sync_off(
        self, poll: Poll, printer: Printer, db_session: Session
    ) -> None:
        printer.provider_material_sync_enabled = False
        db_session.add(printer)
        db_session.commit()

        poll()

        assert _recorded(db_session, printer) == []

    def test_a_repeated_answer_costs_nothing_more_with_provider_sync_off(
        self,
        poll: Poll,
        printer: Printer,
        db_session: Session,
        sql_statements: StatementLog,
    ) -> None:
        poll()
        with sql_statements.recording():
            poll()
        synced = [row.sql for row in sql_statements.statements]
        printer.provider_material_sync_enabled = False
        db_session.add(printer)
        db_session.commit()
        poll(hasMatlStation=False)

        with sql_statements.recording():
            poll(hasMatlStation=False)

        assert [row.sql for row in sql_statements.statements] == synced

    def test_follows_the_slot_in_use(
        self, hub: PrinterHub, poll: Poll, printer: Printer
    ) -> None:
        assert printer.id is not None
        poll()
        feeding = deepcopy(hub.snapshots[printer.id]["material_feed"])

        poll(matlStationInfo={"slotCnt": 4, "currentSlot": 0, "slotInfos": []})

        assert (feeding, hub.snapshots[printer.id]["material_feed"]) == (
            {"slot_key": "flashforge_station:0:2"},
            {"slot_key": None},
        )

    def test_leaves_the_feed_that_follows_a_print_unset(
        self, hub: PrinterHub, poll: Poll, printer: Printer
    ) -> None:
        poll()

        assert printer.id is not None
        assert "active_feed" not in hub.snapshots[printer.id]["print_stats"]
