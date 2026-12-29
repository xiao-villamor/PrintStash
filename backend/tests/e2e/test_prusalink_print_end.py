"""A person reads how a PrusaLink print ended, also when nobody was listening.

The emulated printer drops the job when its print is over, as both PrusaLink
programs do. Nothing here was tried on a printer.
"""

import asyncio

import pytest
import pytest_asyncio
from fastapi import Request
from fastapi.responses import Response

from app.db.models import PrinterProvider
from tests.factories import build_printer
from tests.fakes import mock_prusalink
from tests.fakes.server import start_server

FILE = "cube.gcode"


class Bench:
    def __init__(self, api, headers, printer_id, sim):
        self._api, self._headers, self._printer_id = api, headers, printer_id
        self.sim = sim
        self.reachable = True

    async def _get(self, path):
        reply = await self._api.get(f"/api/v1{path}", headers=self._headers)
        return reply.json()

    async def _until(self, read, expected):
        shown = None
        try:
            async with asyncio.timeout(20):
                while (shown := await read()) != expected:
                    await asyncio.sleep(0.05)
        except TimeoutError:
            pytest.fail(f"expected {expected}, last saw {shown}")

    async def shows_printer(self, expected):
        async def status():
            return (await self._get(f"/printers/{self._printer_id}"))["status"]

        await self._until(status, expected)

    async def shows_jobs(self, *expected):
        async def jobs():
            return [
                (job["state"], job["error"])
                for job in await self._get(f"/printers/{self._printer_id}/jobs")
            ]

        await self._until(jobs, list(expected))


@pytest_asyncio.fixture
async def bench(api, superuser_headers, e2e_db):
    from app.main import app

    emulator, sim = mock_prusalink.create_app(
        print_seconds=600, storage_path="/usb", stored=(FILE,)
    )
    printer = build_printer(e2e_db, provider=PrinterProvider.PRUSALINK)
    found = Bench(api, superuser_headers, printer.id, sim)

    @emulator.middleware("http")
    async def cable(request: Request, call_next):
        if not found.reachable:
            return Response(status_code=503)
        return await call_next(request)

    server = start_server(emulator)
    printer.prusalink_url = server.base_url
    printer.prusalink_auth_mode = "api_key"
    printer.prusalink_api_key = "fixture-key"
    e2e_db.add(printer)
    e2e_db.commit()
    hub = app.state.printer_hub
    hub._provider_builder = app.state.printer_provider_registry
    await hub.add_printer(printer.id)
    yield found
    await hub.stop_all()
    server.stop()


class TestPrusaLinkPrintEnd:
    @pytest.mark.asyncio
    async def test_a_print_that_ends_while_unreachable_is_completed(self, bench):
        bench.sim.start(FILE)
        bench.sim.seek(0.5)
        await bench.shows_jobs(("printing", None))
        bench.reachable = False
        await bench.shows_printer("offline")
        bench.sim.pace(0.001)

        bench.reachable = True

        await bench.shows_jobs(("completed", None))
        bench.sim.reset_file()
        await bench.shows_printer("ready")
        await bench.shows_jobs(("completed", None))

    @pytest.mark.asyncio
    async def test_an_error_at_the_printer_ends_its_print(self, bench):
        bench.sim.start(FILE)
        await bench.shows_jobs(("printing", None))

        bench.sim.fail()

        await bench.shows_printer("error")
        await bench.shows_jobs(("failed", None))
