"""The Canvas of a Centauri Carbon reaches the printer's page.

Each printer here takes a single client, so a second connection would fail.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from typing import Any

import httpx
import pytest
import pytest_asyncio
from printstash_core.printers import elegoo_canvas
from pycentauri import client as pycentauri_client
from sqlmodel import Session

from app.db.models import PrinterProvider
from app.main import app
from tests.factories import build_printer
from tests.fakes.mock_centauri import (
    MockCanvas,
    SimulatedCC2Broker,
    start_cc1_server,
)
from tests.fakes.print_sim import PrintSim

_SlotRows = list[dict[str, Any]]


@pytest.fixture
def canvas() -> MockCanvas:
    return MockCanvas()


@pytest.fixture
def sim() -> PrintSim:
    return PrintSim(total_mm=1000, total_seconds=600, print_seconds=600)


@pytest_asyncio.fixture
async def carbon(
    e2e_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    canvas: MockCanvas,
    sim: PrintSim,
) -> AsyncGenerator[int]:
    server = start_cc1_server(sim, canvas=canvas, max_clients=1)
    monkeypatch.setattr(pycentauri_client, "WS_PORT", server.port)
    monkeypatch.setattr("printstash_core.printers.elegoo_centauri._LIVE_PERIOD_MS", 200)
    printer = build_printer(
        e2e_db,
        provider=PrinterProvider.ELEGOO_CENTAURI,
        elegoo_centauri_host="127.0.0.1",
    )
    assert printer.id is not None
    try:
        await app.state.printer_hub.add_printer(printer.id)
        yield printer.id
    finally:
        await app.state.printer_hub.stop_all()
        server.stop()


@pytest.fixture
def broker(
    monkeypatch: pytest.MonkeyPatch, canvas: MockCanvas, sim: PrintSim
) -> SimulatedCC2Broker:
    broker = SimulatedCC2Broker(sim, canvas=canvas)
    broker.install(monkeypatch)
    return broker


@pytest_asyncio.fixture
async def carbon_2(e2e_db: Session, broker: SimulatedCC2Broker) -> AsyncGenerator[int]:
    printer = build_printer(
        e2e_db,
        provider=PrinterProvider.ELEGOO_CENTAURI,
        elegoo_centauri_host="192.0.2.10",
        provider_variant="elegoo_centauri_carbon_2",
        elegoo_centauri_access_code="mock",
    )
    assert printer.id is not None
    try:
        await app.state.printer_hub.add_printer(printer.id)
        yield printer.id
    finally:
        await app.state.printer_hub.stop_all()


async def _slots_once(
    api: httpx.AsyncClient,
    headers: dict[str, str],
    printer_id: int,
    seen: Callable[[_SlotRows], bool],
) -> _SlotRows:
    async with asyncio.timeout(12):
        while True:
            response = await api.get(
                f"/api/v1/printers/{printer_id}/material-state", headers=headers
            )
            assert response.status_code == 200, response.text
            slots = response.json()["slots"]
            if seen(slots):
                return slots
            await asyncio.sleep(0.05)


_SHOWN = [
    ("elegoo_canvas:0:1", "loaded", "PLA", "ELEGOO", "#1F6FEB"),
    ("elegoo_canvas:0:2", "empty", None, None, None),
    ("elegoo_canvas:0:3", "loaded", "PETG-CF", "Sample Maker", "#E8590C"),
    ("elegoo_canvas:0:4", "loaded", None, None, None),
]


def _shown(slots: _SlotRows) -> list[tuple[object, ...]]:
    return [
        (
            slot["slot_key"],
            slot["state"],
            slot["material_type"],
            slot["material_brand"],
            slot["color_hex"],
        )
        for slot in slots
    ]


@pytest.mark.asyncio
class TestCarbonCanvas:
    async def test_shows_every_tray(
        self,
        api: httpx.AsyncClient,
        superuser_headers: dict[str, str],
        carbon: int,
        canvas: MockCanvas,
    ) -> None:
        slots = await _slots_once(api, superuser_headers, carbon, bool)

        assert _shown(slots) == _SHOWN
        assert {slot["source"] for slot in slots} == {"elegoo_canvas"}
        assert canvas.questions == 1

    async def test_a_canvas_that_stops_answering_keeps_its_trays_as_stale(
        self,
        api: httpx.AsyncClient,
        superuser_headers: dict[str, str],
        carbon: int,
        canvas: MockCanvas,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(elegoo_canvas, "_ASK_EVERY_S", 0.2)
        monkeypatch.setattr(elegoo_canvas, "_ANSWER_WITHIN_S", 0.2)
        await _slots_once(api, superuser_headers, carbon, bool)

        canvas.answers = False
        slots = await _slots_once(
            api,
            superuser_headers,
            carbon,
            lambda rows: all(row["stale"] for row in rows),
        )

        assert _shown(slots) == _SHOWN

    async def test_a_canvas_that_is_taken_off_leaves_the_page(
        self,
        api: httpx.AsyncClient,
        superuser_headers: dict[str, str],
        carbon: int,
        canvas: MockCanvas,
    ) -> None:
        await _slots_once(api, superuser_headers, carbon, bool)

        canvas.connected = False

        assert (
            await _slots_once(api, superuser_headers, carbon, lambda rows: not rows)
            == []
        )


@pytest.mark.asyncio
class TestCarbon2Canvas:
    async def test_follows_a_spool_that_is_taken_out(
        self,
        api: httpx.AsyncClient,
        superuser_headers: dict[str, str],
        carbon_2: int,
        broker: SimulatedCC2Broker,
        canvas: MockCanvas,
    ) -> None:
        slots = await _slots_once(api, superuser_headers, carbon_2, bool)
        assert _shown(slots) == _SHOWN

        canvas.trays[0]["status"] = 0
        broker.push_canvas()
        slots = await _slots_once(
            api,
            superuser_headers,
            carbon_2,
            lambda rows: rows[0]["state"] == "empty",
        )

        assert slots[0]["material_type"] is None
        assert (canvas.questions, len(broker.sessions)) == (1, 1)
