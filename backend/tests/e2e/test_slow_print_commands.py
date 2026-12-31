"""A Klipper macro that heats and purges is one command, however long it takes.

Moonraker answers a pause, resume or cancel when the macro ends. A second click
meanwhile would repeat the heating and the purge.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
import pytest
import pytest_asyncio
from printstash_core.printers import moonraker

from app.main import app
from tests.e2e._native_monitors import observed_job
from tests.fakes.mock_printer import MockState, create_app
from tests.fakes.server import start_server


@dataclass
class Bench:
    api: httpx.AsyncClient
    headers: dict[str, str]
    printer_id: int
    device: MockState

    async def press(self, action: str) -> httpx.Response:
        return await self.api.post(
            f"/api/v1/printers/{self.printer_id}/{action}", headers=self.headers
        )

    async def shows(self, state: str) -> None:
        await observed_job(self.api, self.headers, self.printer_id, state)

    def received(self) -> list[str]:
        return [entry["command"] for entry in self.device.received]

    async def begins(self, action: str) -> None:
        async with asyncio.timeout(10):
            while action not in self.received():
                await asyncio.sleep(0.01)


@pytest_asyncio.fixture
async def bench(api, superuser_headers) -> AsyncIterator[Bench]:
    emulator, device = create_app(macro_seconds=1.0, print_seconds=120)
    device.start("existing.gcode")
    server = start_server(emulator)
    try:
        registered = await api.post(
            "/api/v1/printers",
            headers=superuser_headers,
            json={"name": "Slow macros", "moonraker_url": server.base_url},
        )
        assert registered.status_code == 201, registered.text
        printing = Bench(api, superuser_headers, registered.json()["id"], device)
        await printing.shows("printing")
        yield printing
    finally:
        await app.state.printer_hub.stop_all()
        server.stop()


class TestSlowPrintCommands:
    @pytest.mark.asyncio
    async def test_a_second_click_does_not_repeat_the_macro(self, bench: Bench) -> None:
        assert (await bench.press("pause")).status_code == 200
        await bench.shows("paused")

        resuming = asyncio.create_task(bench.press("resume"))
        await bench.begins("resume")
        second = await bench.press("resume")

        assert second.status_code == 409, second.text
        assert second.json()["detail"] == "printer_command_in_progress"
        assert (await resuming).status_code == 200
        await bench.shows("printing")
        assert bench.received() == ["pause", "resume"]

    @pytest.mark.asyncio
    async def test_the_live_state_settles_an_unconfirmed_cancel(
        self, bench: Bench, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(moonraker, "_PRINT_COMMAND_TIMEOUT", 0.2)

        answer = await bench.press("cancel")

        assert answer.status_code == 502, answer.text
        assert answer.json()["detail"] == "printer_command_unconfirmed"
        await bench.shows("cancelled")
        assert bench.received() == ["cancel"]
