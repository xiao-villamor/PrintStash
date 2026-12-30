"""A person reads what an Elegoo or UltiMaker printer does, and why it stopped.

Runs against emulators. Nothing here was tried on a printer.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
import pytest_asyncio
from printstash_core_testkit.mock_ultimaker import create_app

from app.db.models import PrinterProvider
from tests.factories import build_printer
from tests.fakes.mock_centauri import SimulatedCC2Broker
from tests.fakes.print_sim import PrintSim
from tests.fakes.server import start_server

Snapshot = dict[str, Any]


@pytest_asyncio.fixture
async def watch(api, superuser_headers):
    """Follow a printer until its status page says what ``done`` waits for."""
    from app.main import app

    hub = app.state.printer_hub
    hub._provider_builder = app.state.printer_provider_registry

    async def until(printer_id: int, done: Callable[[Snapshot], bool]) -> Snapshot:
        await hub.add_printer(printer_id)
        async with asyncio.timeout(10):
            while True:
                reply = await api.get(
                    f"/api/v1/printers/{printer_id}/status", headers=superuser_headers
                )
                snapshot = reply.json()["snapshot"]
                if done(snapshot):
                    return snapshot
                await asyncio.sleep(0.01)

    yield until
    await hub.stop_all()


def stage(snapshot: Snapshot) -> str | None:
    return snapshot.get("print_stats", {}).get("stage")


class TestStopReasons:
    @pytest.mark.asyncio
    async def test_a_carbon_2_heats_the_bed_then_stops_with_a_reason(
        self, e2e_db, monkeypatch, watch
    ):
        sim = PrintSim(total_mm=1000.0, total_seconds=600.0, print_seconds=600.0)
        sim.start("bracket.gcode")
        broker = SimulatedCC2Broker(sim)
        broker.step = 1405
        broker.install(monkeypatch)
        printer = build_printer(
            e2e_db,
            provider=PrinterProvider.ELEGOO_CENTAURI,
            provider_variant="elegoo_centauri_carbon_2",
            elegoo_centauri_host="192.0.2.10",
            elegoo_centauri_access_code="mock",
        )
        assert printer.id is not None

        heating = await watch(printer.id, lambda seen: stage(seen) is not None)
        sim.pause()
        broker.step, broker.exceptions = None, [1211, 1299, 109]
        broker.push(
            {
                "machine_status": {
                    "status": 2,
                    "sub_status": 2502,
                    "exception_status": broker.exceptions,
                },
                "print_status": {"state": "paused"},
            }
        )
        stopped = await watch(printer.id, lambda seen: bool(seen["faults"]["active"]))

        assert stage(heating) == "bed_heating"
        assert heating["faults"] == {"active": [], "maintenance": []}
        assert stopped["print_stats"]["state"] == "paused"
        assert stage(stopped) is None
        assert [
            (fault["code"], fault["cause"]) for fault in stopped["faults"]["active"]
        ] == [("1211", "filament_runout"), ("1299", None)]
        assert stopped["faults"]["maintenance"] == [
            {"code": "109", "task": "replace_air_filter"}
        ]

    @pytest.mark.asyncio
    async def test_a_paused_ultimaker_says_no_filament_flows(self, e2e_db, watch):
        app, device = create_app()
        device.status, device.pause_source = "paused", "flowsensor"
        server = start_server(app)
        try:
            printer = build_printer(
                e2e_db,
                provider=PrinterProvider.ULTIMAKER,
                ultimaker_url=server.base_url,
            )
            assert printer.id is not None
            paused = await watch(printer.id, lambda seen: stage(seen) is not None)
        finally:
            server.stop()

        assert (paused["print_stats"]["state"], stage(paused)) == (
            "paused",
            "paused_no_flow",
        )
