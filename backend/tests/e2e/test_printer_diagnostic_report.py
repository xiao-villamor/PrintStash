"""An administrator can send a report on a Bambu printer without giving it away.

The fake printer answers like a real one: its reports are full of its serial,
its address and the names of files. None of it may reach the report, whether it
was heard while listening or while checking.
"""

import asyncio
import json

import pytest
from printstash_core.printers.bambu import BambuClient

from app.db.models import PrinterProvider
from tests.factories import build_printer
from tests.fakes.mock_bambu import make_mqtt_factory
from tests.fakes.print_sim import PrintSim

SERIAL = "01P00A000000001"
ACCESS_CODE = "31415926"
FULL_REPORT = {
    "print": {
        "command": "push_status",
        "gcode_state": "PAUSE",
        "stg_cur": 6,
        "print_error": 0x07008011,
        "wifi_signal": "-52dBm",
        "fun": "1",
        "subtask_name": "Prototype for Ana",
        "gcode_file": f"/cache/{SERIAL}.gcode.3mf",
        "net": {"info": [{"ip": 16777343}]},
        "ipcam": {"rtsp_url": f"rtsps://bblp:{ACCESS_CODE}@127.0.0.1:322/"},
        "ams": {
            "ams": [
                {
                    "id": "0",
                    "humidity_raw": "31",
                    "tray": [{"id": "0", "tray_type": "PLA", "tray_uuid": SERIAL}],
                }
            ]
        },
    }
}


@pytest.fixture
def printer(e2e_db, monkeypatch):
    factory, _ = make_mqtt_factory(
        PrintSim(total_mm=1000, total_seconds=10, print_seconds=1),
        expected_access_code=ACCESS_CODE,
        pushall_report=FULL_REPORT,
    )
    monkeypatch.setattr(BambuClient, "_default_mqtt_client", staticmethod(factory))
    return build_printer(
        e2e_db,
        name="Ana's desk",
        provider=PrinterProvider.BAMBU_LAN,
        bambu_host="127.0.0.1",
        bambu_serial=SERIAL,
        bambu_access_code=ACCESS_CODE,
    )


def _knows_the_printer(hub, printer_id):
    device = (hub.snapshots.get(printer_id) or {}).get("device") or {}
    return {"firmware", "wifi_dbm"} <= device.keys()


async def _until_heard(hub, printer_id):
    async with asyncio.timeout(10):
        while not _knows_the_printer(hub, printer_id):
            await asyncio.sleep(0.01)


class TestDiagnosticReport:
    @pytest.mark.asyncio
    async def test_a_report_explains_the_pause_without_identifying_the_printer(
        self, api, superuser_headers, printer
    ):
        from app.main import app

        hub = app.state.printer_hub
        hub._provider_builder = app.state.printer_provider_registry
        await hub.add_printer(printer.id)
        await _until_heard(hub, printer.id)

        base = f"/api/v1/printers/{printer.id}"
        response = await api.get(f"{base}/diagnostic-report", headers=superuser_headers)
        status = await api.get(f"{base}/status", headers=superuser_headers)
        await hub.stop_all()

        report = response.json()
        assert (report["model"], report["status"]["print_stats"]["stage"]) == (
            "Bambu Lab P1S",
            "paused_filament_runout",
        )
        assert report["status"]["device"] == {
            "firmware": "01.09.01.00",
            "wifi_dbm": -52,
            "developer_mode": "on",
        }
        assert report["status"]["faults"]["active"][0]["cause"] == "filament_runout"
        assert status.json()["snapshot"]["material_units"]["units"][0]["name"] == "A"
        assert report["said_while_checking"] != []
        assert report["said_before"]["heard_here"] is True
        private = (SERIAL, ACCESS_CODE, "127.0.0.1", "16777343", "Ana", "gcode.3mf")
        assert [word for word in private if word in json.dumps(report)] == []
