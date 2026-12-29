"""The CFS of a printer with stock Creality firmware reaches the printer's page."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from typing import Any

import httpx
import pytest
import pytest_asyncio
from printstash_core.printers import creality_lan_cfs
from printstash_core_testkit.mock_creality import CrealityDevice, create_app

from app.main import app
from tests.fakes.server import start_server

_SlotRows = list[dict[str, Any]]


@pytest_asyncio.fixture
async def monitor(
    api: httpx.AsyncClient, superuser_headers: dict[str, str]
) -> AsyncGenerator[tuple[CrealityDevice, int]]:
    emulator, device = create_app("finish")
    device.cfs = True
    server = start_server(emulator)
    try:
        registered = await api.post(
            "/api/v1/printers",
            headers=superuser_headers,
            json={
                "name": "Workshop K2",
                "provider": "creality_lan",
                "creality_url": f"ws://127.0.0.1:{server.port}",
            },
        )
        assert registered.status_code == 201, registered.text
        yield device, registered.json()["id"]
    finally:
        await app.state.printer_hub.stop_all()
        server.stop()


async def _slots_once(
    api: httpx.AsyncClient,
    headers: dict[str, str],
    printer_id: int,
    seen: Callable[[_SlotRows], bool],
) -> _SlotRows:
    async with asyncio.timeout(10):
        while True:
            response = await api.get(
                f"/api/v1/printers/{printer_id}/material-state", headers=headers
            )
            assert response.status_code == 200, response.text
            slots = response.json()["slots"]
            if seen(slots):
                return slots
            await asyncio.sleep(0.05)


@pytest.mark.asyncio
class TestCrealityLanCfs:
    async def test_shows_every_slot_beside_the_external_spool(
        self,
        api: httpx.AsyncClient,
        superuser_headers: dict[str, str],
        monitor: tuple[CrealityDevice, int],
    ) -> None:
        device, printer_id = monitor

        slots = await _slots_once(api, superuser_headers, printer_id, bool)

        by_key = {
            slot["slot_key"]: (
                slot["state"],
                slot["presence_basis"],
                slot["material_type"],
                slot["color_hex"],
            )
            for slot in slots
        }
        assert by_key == {
            "creality_cfs:1:A": ("loaded", "tag", "PLA", "#1F6FEB"),
            "creality_cfs:1:B": ("empty", "unknown", None, None),
            "creality_cfs:1:C": ("loaded", "unknown", "PETG", "#E8590C"),
            "creality_cfs:1:D": ("loaded", "unknown", None, None),
            "creality_cfs:external": ("unknown", "declared", "TPU", "#2B8A3E"),
        }
        assert {slot["source"] for slot in slots} == {"creality_cfs"}
        assert {slot["stale"] for slot in slots} == {False}
        assert (device.cfs_questions, device.commands) == (1, 0)

    async def test_follows_a_spool_that_is_taken_out(
        self,
        api: httpx.AsyncClient,
        superuser_headers: dict[str, str],
        monitor: tuple[CrealityDevice, int],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        device, printer_id = monitor
        monkeypatch.setattr(creality_lan_cfs, "_ASK_AFTER_CHANGE_S", 0)
        await _slots_once(api, superuser_headers, printer_id, bool)

        device.change_slot(1, 0, state=0)
        slots = await _slots_once(
            api,
            superuser_headers,
            printer_id,
            lambda rows: (
                {row["slot_key"]: row["state"] for row in rows}["creality_cfs:1:A"]
                == "empty"
            ),
        )

        assert slots[0]["material_type"] is None

    async def test_a_cfs_that_stops_answering_keeps_its_slots_as_stale(
        self,
        api: httpx.AsyncClient,
        superuser_headers: dict[str, str],
        monitor: tuple[CrealityDevice, int],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        device, printer_id = monitor
        monkeypatch.setattr(creality_lan_cfs, "_ASK_AFTER_CHANGE_S", 0)
        monkeypatch.setattr(creality_lan_cfs, "_ANSWER_WITHIN_S", 0.2)
        await _slots_once(api, superuser_headers, printer_id, bool)

        device.boxes = None
        device.broadcasts.append({"boxState": {"id": 1, "state": 0}})
        slots = await _slots_once(
            api,
            superuser_headers,
            printer_id,
            lambda rows: all(row["stale"] for row in rows),
        )

        assert [slot["material_type"] for slot in slots].count("PLA") == 1
        assert len(slots) == 5

    async def test_a_printer_that_no_longer_mentions_a_cfs_shows_its_slots_as_stale(
        self,
        api: httpx.AsyncClient,
        superuser_headers: dict[str, str],
        monitor: tuple[CrealityDevice, int],
    ) -> None:
        device, printer_id = monitor
        await _slots_once(api, superuser_headers, printer_id, bool)

        await app.state.printer_hub.remove_printer(printer_id)
        device.cfs = False
        await app.state.printer_hub.add_printer(printer_id)
        slots = await _slots_once(
            api,
            superuser_headers,
            printer_id,
            lambda rows: all(row["stale"] for row in rows),
        )

        assert len(slots) == 5
