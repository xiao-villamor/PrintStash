"""A person reads both nozzles of a Bambu printer, and its upkeep apart from faults.

Runs against the MQTT emulator. Nothing here was tried on a printer.
"""

from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio
from printstash_core.printers.bambu import BambuClient

from app.db.models import PrinterProvider
from tests.factories import build_printer
from tests.fakes.mock_bambu import FakePanel, make_mqtt_factory
from tests.fakes.print_sim import PrintSim

ACCESS_CODE = "31415926"
LUBRICATE_SCREWS = (0x05010400, 0x00030002)
CLEAN_FILTER = (0x05010400, 0x00030007)
FEED_PROBLEM = (0x07000200, 0x00020003)


@pytest.fixture
def panel():
    return FakePanel()


@pytest.fixture
def printer(e2e_db, monkeypatch, panel):
    factory, _ = make_mqtt_factory(
        PrintSim(total_mm=1000, total_seconds=10, print_seconds=1), panel=panel
    )
    monkeypatch.setattr(BambuClient, "_default_mqtt_client", staticmethod(factory))
    return build_printer(
        e2e_db,
        provider=PrinterProvider.BAMBU_LAN,
        bambu_host="127.0.0.1",
        bambu_serial="09400A000000001",
        bambu_access_code=ACCESS_CODE,
    )


@pytest_asyncio.fixture
async def read_status(api, superuser_headers, printer):
    from app.main import app

    hub = app.state.printer_hub
    hub._provider_builder = app.state.printer_provider_registry

    async def read():
        await hub.add_printer(printer.id)
        snapshot = {}
        async with asyncio.timeout(10):
            while "faults" not in snapshot:
                await asyncio.sleep(0.01)
                reply = await api.get(
                    f"/api/v1/printers/{printer.id}/status", headers=superuser_headers
                )
                snapshot = reply.json()["snapshot"]
        return snapshot

    yield read
    await hub.stop_all()


class TestBambuPrinterReadings:
    @pytest.mark.asyncio
    async def test_reads_both_nozzles_with_the_one_in_use(self, panel, read_status):
        panel.nozzles = [(38, 0), (218, 220)]
        panel.active_nozzle = 1

        snapshot = await read_status()

        assert snapshot["temperature_sensor nozzle T0"] == {
            "side": "right",
            "temperature": 38,
            "target": 0,
        }
        assert snapshot["temperature_sensor nozzle T1"] == {
            "side": "left",
            "temperature": 218,
            "target": 220,
        }
        assert snapshot["toolhead"] == {"extruder": "extruder1"}
        assert snapshot["extruder"] == {"temperature": 218, "target": 220}

    @pytest.mark.asyncio
    async def test_a_healthy_printer_that_asks_for_upkeep_has_no_fault(
        self, panel, read_status
    ):
        panel.health = [LUBRICATE_SCREWS, CLEAN_FILTER]

        assert (await read_status())["faults"] == {
            "active": [],
            "maintenance": [
                {"code": "0501_0400_0003_0002", "task": "lubricate_lead_screws"},
                {"code": "0501_0400_0003_0007", "task": "clean_air_filter"},
            ],
        }

    @pytest.mark.asyncio
    async def test_a_fault_stays_one_beside_a_request_for_upkeep(
        self, panel, read_status
    ):
        panel.health = [LUBRICATE_SCREWS, FEED_PROBLEM]

        faults = (await read_status())["faults"]

        assert [fault["code"] for fault in faults["active"]] == ["0700_0200_0002_0003"]
        assert [item["task"] for item in faults["maintenance"]] == [
            "lubricate_lead_screws"
        ]
