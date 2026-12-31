"""What a Klipper printer's material station holds reaches the printer's page."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import asynccontextmanager
from functools import partial
from typing import Any

import httpx
import pytest
from sqlmodel import Session

from app.db.models import Printer
from app.main import app
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_provider import (
    build_provider_registry,
    get_provider_client,
)
from tests.factories import build_printer
from tests.fakes.mock_printer import MockState, create_app
from tests.fakes.printer_hub import build_hub
from tests.fakes.server import RunningServer, start_server

_SlotRows = list[dict[str, Any]]


@pytest.fixture
def device(
    request: pytest.FixtureRequest,
) -> Iterator[tuple[RunningServer, MockState]]:
    app, state = create_app(station=request.param)
    server = start_server(app)
    try:
        yield server, state
    finally:
        server.stop()


@asynccontextmanager
async def _watching(printer: Printer) -> AsyncGenerator[None]:
    hub = build_hub(
        provider_builder=partial(
            get_provider_client, registry=build_provider_registry()
        )
    )
    assert printer.id is not None
    await hub.add_printer(printer.id)
    try:
        yield
    finally:
        await hub.stop_all()


async def _slots_once(
    api: httpx.AsyncClient,
    headers: dict[str, str],
    printer: Printer,
    seen: Callable[[_SlotRows], bool],
) -> _SlotRows:
    async with asyncio.timeout(8):
        while True:
            response = await api.get(
                f"/api/v1/printers/{printer.id}/material-state", headers=headers
            )
            assert response.status_code == 200, response.text
            slots = [
                slot
                for slot in response.json()["slots"]
                if slot["source"] != "moonraker_spoolman"
            ]
            if seen(slots):
                return slots
            await asyncio.sleep(0.05)


@pytest.mark.asyncio
class TestMaterialStations:
    @pytest.mark.parametrize(
        ("device", "count", "first", "states"),
        [
            pytest.param(
                "qidi_box",
                4,
                ("qidi_box:0:1", "sensor", "PLA", "QIDI", "#1F6FEB", 12),
                ["loaded", "empty", "loaded", "unknown"],
                id="qidi-box",
            ),
            pytest.param(
                "qidi_box_names",
                17,
                ("qidi_box:0:1", "sensor", "PLA", "QIDI", "#1F6FEB", 12),
                ["loaded", "empty", "loaded", "unknown"],
                id="four-qidi-boxes",
            ),
            pytest.param(
                "qidi_box_extras",
                4,
                ("qidi_box:0:1", "sensor", "PLA", "QIDI", "#1F6FEB", None),
                ["loaded", "empty", "loaded", "unknown"],
                id="qidi-q2",
            ),
            pytest.param(
                "happy_hare",
                8,
                (
                    *("happy_hare:0:0", "unknown"),
                    *("PLA", "Sample Maker", "#1F6FEB", 31),
                ),
                ["loaded", "empty", "loaded", "unknown"],
                id="happy-hare",
            ),
            pytest.param(
                "ace",
                4,
                (
                    *("happy_hare:0:0", "unknown"),
                    *("PLA", "Sample Maker", "#1F6FEB", None),
                ),
                ["loaded", "empty", "loaded", "unknown"],
                id="ace",
            ),
            pytest.param(
                "snapmaker_u1",
                4,
                ("snapmaker_u1:0:1", "sensor", "PLA", "Snapmaker", "#1F6FEB", 21),
                ["loaded", "empty", "loaded", "loaded"],
                id="snapmaker-u1",
            ),
            pytest.param(
                "lane_changer",
                4,
                (
                    *("moonraker_lanes:0:0", "unknown"),
                    *("PLA", "Sample Maker", "#1F6FEB", 31),
                ),
                ["unknown"] * 4,
                id="lane-changer",
            ),
            pytest.param(
                "written_lanes",
                4,
                ("moonraker_lanes:0:0", "unknown", "PLA", None, "#1F6FEB", None),
                ["unknown"] * 4,
                id="written-lanes",
            ),
        ],
        indirect=["device"],
    )
    async def test_shows_what_each_slot_holds(
        self,
        api: httpx.AsyncClient,
        e2e_db: Session,
        superuser_headers: dict[str, str],
        device: tuple[RunningServer, MockState],
        count: int,
        first: tuple[object, ...],
        states: list[str],
    ) -> None:
        server, _ = device
        printer = build_printer(e2e_db, moonraker_url=server.base_url)

        async with _watching(printer):
            slots = await _slots_once(api, superuser_headers, printer, bool)

        assert len(slots) == count
        by_key = {slot["slot_key"]: slot for slot in slots}
        slot = by_key[str(first[0])]
        assert (
            slot["slot_key"],
            slot["presence_basis"],
            slot["material_type"],
            slot["material_brand"],
            slot["color_hex"],
            slot["external_spool_id"],
        ) == first
        assert [slot["state"] for slot in slots[:4]] == states
        assert {slot["stale"] for slot in slots} == {False}

    @pytest.mark.parametrize("device", ["qidi_box_extras"], indirect=True)
    async def test_a_qidi_box_that_goes_silent_keeps_its_slots_as_stale(
        self,
        api: httpx.AsyncClient,
        e2e_db: Session,
        superuser_headers: dict[str, str],
        device: tuple[RunningServer, MockState],
    ) -> None:
        server, state = device
        printer = build_printer(e2e_db, moonraker_url=server.base_url)

        async with _watching(printer):
            await _slots_once(
                api,
                superuser_headers,
                printer,
                lambda rows: bool(rows) and not rows[0]["stale"],
            )
            state.station["box_extras"] = {"boxes": None}

            slots = await _slots_once(
                api,
                superuser_headers,
                printer,
                lambda rows: all(row["stale"] for row in rows),
            )

        assert [slot["material_type"] for slot in slots] == [
            "PLA",
            None,
            "PETG-CF",
            "PETG",
        ]

    @pytest.mark.parametrize("device", ["happy_hare"], indirect=True)
    async def test_follows_a_spool_that_is_taken_out(
        self,
        api: httpx.AsyncClient,
        e2e_db: Session,
        superuser_headers: dict[str, str],
        device: tuple[RunningServer, MockState],
    ) -> None:
        server, state = device
        printer = build_printer(e2e_db, moonraker_url=server.base_url)

        async with _watching(printer):
            await _slots_once(api, superuser_headers, printer, bool)
            state.station["mmu"]["gate_status"] = [0] * 8

            slots = await _slots_once(
                api,
                superuser_headers,
                printer,
                lambda rows: {row["state"] for row in rows} == {"empty"},
            )

        assert {slot["material_type"] for slot in slots} == {None}

    @pytest.mark.parametrize("device", ["happy_hare"], indirect=True)
    async def test_turning_material_sync_on_reads_the_station_again(
        self,
        api: httpx.AsyncClient,
        e2e_db: Session,
        superuser_headers: dict[str, str],
        device: tuple[RunningServer, MockState],
    ) -> None:
        server, _ = device
        printer = build_printer(
            e2e_db,
            moonraker_url=server.base_url,
            provider_material_sync_enabled=False,
        )
        hub: PrinterHub = app.state.printer_hub
        assert printer.id is not None
        await hub.add_printer(printer.id)
        try:
            async with asyncio.timeout(8):
                while printer.id not in hub._station_reports:
                    await asyncio.sleep(0.05)
            refused = await _slots_once(
                api, superuser_headers, printer, lambda rows: True
            )
            response = await api.patch(
                f"/api/v1/printers/{printer.id}",
                headers=superuser_headers,
                json={"provider_material_sync_enabled": True},
            )
            assert response.status_code == 200, response.text

            slots = await _slots_once(api, superuser_headers, printer, bool)
        finally:
            await hub.stop_all()

        assert (len(refused), len(slots)) == (0, 8)

    @pytest.mark.parametrize("device", ["written_lanes"], indirect=True)
    async def test_asks_an_idle_printer_for_its_lanes_once(
        self,
        api: httpx.AsyncClient,
        e2e_db: Session,
        superuser_headers: dict[str, str],
        device: tuple[RunningServer, MockState],
    ) -> None:
        server, state = device
        printer = build_printer(e2e_db, moonraker_url=server.base_url)

        async with _watching(printer):
            await _slots_once(api, superuser_headers, printer, bool)
            await asyncio.sleep(1)

        assert state.lane_reads == 1

    @pytest.mark.parametrize("device", ["snapmaker_u1"], indirect=True)
    async def test_an_unreachable_printer_keeps_its_slots_as_stale(
        self,
        api: httpx.AsyncClient,
        e2e_db: Session,
        superuser_headers: dict[str, str],
        device: tuple[RunningServer, MockState],
    ) -> None:
        server, _ = device
        printer = build_printer(e2e_db, moonraker_url=server.base_url)

        async with _watching(printer):
            await _slots_once(api, superuser_headers, printer, bool)
            server.stop()

            slots = await _slots_once(
                api,
                superuser_headers,
                printer,
                lambda rows: all(row["stale"] for row in rows),
            )

        assert [slot["material_type"] for slot in slots] == ["PLA", None, "PETG", None]
