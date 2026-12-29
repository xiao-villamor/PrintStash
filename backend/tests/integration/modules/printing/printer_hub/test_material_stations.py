"""The hub records what a Klipper printer's material station says of its slots.

A failed reading must not look current, and a station that was replaced must not
leave its slots beside the new one's.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from printstash_core.printers.models import MoonrakerConfig
from printstash_core.printers.moonraker import MoonrakerClient
from printstash_core_testkit.mock_material_stations import StationScene
from printstash_core_testkit.mock_printer import create_app
from sqlmodel import Session, select

from app.db.models import (
    MaterialSource,
    Printer,
    PrinterMaterialSlot,
    PrinterProvider,
    PrinterStatus,
)
from app.modules.printing.materials import read_material_state
from app.modules.printing.printer_hub import PrinterHub
from app.schemas.materials import MaterialSlotRead
from tests.factories import build_material_slot, build_printer

from .conftest import StationFrames


@pytest.fixture
def printer(db_session: Session) -> Printer:
    return build_printer(
        db_session,
        name="Workshop",
        moonraker_url="http://workshop",
        status=PrinterStatus.READY,
    )


def _connect(deliver: StationFrames, printer: Printer, scene: StationScene) -> None:
    objects = scene.objects()
    deliver(printer, objects, listed=list(objects))


def _recorded(session: Session, printer: Printer) -> list[MaterialSlotRead]:
    session.expire_all()
    assert printer.id is not None
    return read_material_state(session, printer.id).slots


def _station_staleness(session: Session, printer: Printer) -> set[bool]:
    return {
        slot.stale
        for slot in _recorded(session, printer)
        if slot.source is MaterialSource.HAPPY_HARE
    }


def _facts(slot: MaterialSlotRead) -> tuple[Any, ...]:
    return (
        slot.slot_key,
        slot.state.value,
        slot.presence_basis.value,
        slot.material_type,
        slot.material_brand,
        slot.color_hex,
        slot.external_spool_id,
    )


class TestMaterialStations:
    def test_records_each_happy_hare_gate(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        _connect(station_frame, printer, StationScene.HAPPY_HARE)

        slots = _recorded(db_session, printer)
        assert len(slots) == 8
        assert [_facts(slot) for slot in slots[:4]] == [
            (
                *("happy_hare:0:0", "loaded", "unknown"),
                *("PLA", "Sample Maker", "#1F6FEB", 31),
            ),
            ("happy_hare:0:1", "empty", "unknown", None, None, None, None),
            ("happy_hare:0:2", "loaded", "unknown", "PETG", None, "#FFA500", 32),
            (
                *("happy_hare:0:3", "unknown", "unknown"),
                *("ABS", "Other Maker", "#2B8A3E", None),
            ),
        ]

    def test_records_an_ace_without_its_invented_spool_numbers(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        _connect(station_frame, printer, StationScene.ACE)

        slots = _recorded(db_session, printer)
        assert [slot.material_type for slot in slots] == ["PLA", None, "PETG", "ABS"]
        assert {slot.external_spool_id for slot in slots} == {None}

    def test_records_each_snapmaker_toolhead(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        _connect(station_frame, printer, StationScene.SNAPMAKER_U1)

        assert [_facts(slot) for slot in _recorded(db_session, printer)] == [
            (
                *("snapmaker_u1:0:1", "loaded", "sensor"),
                *("PLA", "Snapmaker", "#1F6FEB", 21),
            ),
            ("snapmaker_u1:0:2", "empty", "sensor", None, None, None, None),
            (
                *("snapmaker_u1:0:3", "loaded", "tag"),
                *("PETG", "Sample Maker", "#E8590C", None),
            ),
            ("snapmaker_u1:0:4", "loaded", "declared", None, None, None, None),
        ]

    def test_names_no_inventory_spool(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        _connect(station_frame, printer, StationScene.HAPPY_HARE)

        assert {slot.spool_id for slot in _recorded(db_session, printer)} == {None}

    def test_records_the_largest_station(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        _connect(station_frame, printer, StationScene.HAPPY_HARE_LARGE)

        assert len(_recorded(db_session, printer)) == 64

    def test_an_unreadable_report_leaves_the_last_slots_stale(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        _connect(station_frame, printer, StationScene.HAPPY_HARE)
        before = _recorded(db_session, printer)

        station_frame(printer, {"mmu": {"num_gates": 400}})

        after = _recorded(db_session, printer)
        assert [_facts(slot) for slot in after] == [_facts(slot) for slot in before]
        assert ({row.stale for row in before}, {row.stale for row in after}) == (
            {False},
            {True},
        )

    def test_a_readable_report_makes_the_slots_current_again(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        _connect(station_frame, printer, StationScene.HAPPY_HARE)
        station_frame(printer, {"mmu": {"num_gates": 400}})

        station_frame(printer, {"mmu": {"num_gates": 8}})

        assert {slot.stale for slot in _recorded(db_session, printer)} == {False}

    def test_a_new_connection_keeps_the_slots_stale_until_the_station_answers(
        self,
        hub: PrinterHub,
        station_frame: StationFrames,
        printer: Printer,
        db_session: Session,
    ) -> None:
        _connect(station_frame, printer, StationScene.HAPPY_HARE)
        app, _ = create_app(station=StationScene.HAPPY_HARE)

        async def reconnect() -> None:
            client = MoonrakerClient(
                MoonrakerConfig("http://workshop"),
                http_client_factory=lambda: httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app)
                ),
            )
            reply = await client.query_status()
            await client.aclose()
            assert printer.id is not None
            hub._status_connections[printer.id] = connection = object()
            await hub._handle_status(
                printer.id,
                reply["result"]["status"],
                is_bootstrap=True,
                provider=PrinterProvider.MOONRAKER,
                connection=connection,
            )

        asyncio.run(reconnect())
        waiting = _station_staleness(db_session, printer)
        _connect(station_frame, printer, StationScene.HAPPY_HARE)

        answered = _station_staleness(db_session, printer)
        assert (waiting, answered) == ({True}, {False})

    def test_records_a_report_with_values_the_database_refuses(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        _connect(station_frame, printer, StationScene.HAPPY_HARE)

        station_frame(
            printer,
            {"mmu": {"gate_spool_id": [2**70] * 8, "gate_material": ["AB\ud800S"] * 8}},
        )

        slots = _recorded(db_session, printer)
        assert {slot.material_type for slot in slots} == {"ABS", None}
        assert {slot.external_spool_id for slot in slots} == {None}

    def test_a_replaced_station_leaves_no_slots(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        _connect(station_frame, printer, StationScene.HAPPY_HARE)

        _connect(station_frame, printer, StationScene.SNAPMAKER_U1)

        assert {slot.source.value for slot in _recorded(db_session, printer)} == {
            "snapmaker_u1"
        }

    def test_a_removed_station_leaves_no_slots(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        _connect(station_frame, printer, StationScene.HAPPY_HARE)

        station_frame(printer, {}, listed=[])

        assert _recorded(db_session, printer) == []

    def test_leaves_the_operators_own_slots_alone(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        build_material_slot(db_session, printer, slot_key="shelf")

        station_frame(printer, {}, listed=[])

        assert [slot.slot_key for slot in _recorded(db_session, printer)] == ["shelf"]

    def test_leaves_another_printers_slots_alone(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        other = build_printer(db_session, name="Other", moonraker_url="http://other")
        _connect(station_frame, other, StationScene.HAPPY_HARE)

        _connect(station_frame, printer, StationScene.SNAPMAKER_U1)

        rows = db_session.exec(
            select(PrinterMaterialSlot).where(
                PrinterMaterialSlot.printer_id == other.id
            )
        ).all()
        assert len(rows) == 8

    def test_keeps_the_raw_station_out_of_the_live_snapshot(
        self,
        hub: PrinterHub,
        station_frame: StationFrames,
        printer: Printer,
        db_session: Session,
    ) -> None:
        _connect(station_frame, printer, StationScene.SNAPMAKER_U1)

        assert [set(snapshot) for snapshot in hub.snapshots.values()] == [{"webhooks"}]
