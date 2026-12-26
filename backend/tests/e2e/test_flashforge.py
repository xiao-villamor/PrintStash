"""An observed Flashforge print reaches the fleet and Statistics over the real LAN adapter."""

import asyncio

import pytest
import pytest_asyncio
from printstash_core_testkit.mock_flashforge import create_app

from app.main import app
from tests.e2e._native_monitors import observed_job, read
from tests.fakes.server import start_server


@pytest_asyncio.fixture
async def monitor(api, superuser_headers, request):
    emulator, device = create_app(getattr(request, "param", "5m"))
    server = start_server(emulator)
    try:
        registered = await api.post(
            "/api/v1/printers",
            headers=superuser_headers,
            json={
                "name": "Workshop 5M",
                "provider": "flashforge",
                "flashforge_url": server.base_url,
                "flashforge_serial": device.serial,
                "flashforge_check_code": device.check_code,
            },
        )
        assert registered.status_code == 201, registered.text
        assert device.check_code not in registered.text
        yield device, registered.json()["id"]
    finally:
        await app.state.printer_hub.stop_all()
        server.stop()


class TestFlashForge:
    @pytest.mark.asyncio
    async def test_records_one_observed_print(self, api, superuser_headers, monitor):
        device, printer_id = monitor
        printing = await observed_job(api, superuser_headers, printer_id, "printing")
        assert printing["source"] == "external"
        assert printing["external_current_layer"] == 10
        assert printing["external_total_layers"] == 40
        fleet = await read(api, superuser_headers, "fleet/summary")
        (printer,) = fleet["printers"]
        assert printer["current_job_name"] == "cube.3mf"
        assert printer["remaining_minutes"] == 2

        device.detail["status"] = "paused"
        paused = await observed_job(api, superuser_headers, printer_id, "paused")
        assert paused["id"] == printing["id"]
        fleet = await read(api, superuser_headers, "fleet/summary")
        assert fleet["printers"][0]["remaining_minutes"] is None

        device.detail.update(status="completed", printDuration=181, printProgress=1)
        completed = await observed_job(api, superuser_headers, printer_id, "completed")
        assert completed["id"] == printing["id"]
        assert completed["actual_duration_s"] == 181
        assert completed["external_total_layers"] == 40
        stats = await read(api, superuser_headers, "models/stats/prints")
        assert stats["total_prints"] == 1
        assert stats["total_filament_g"] is None
        assert stats["data_coverage"]["recorded_filament"] == 0

    @pytest.mark.asyncio
    async def test_recovers_after_pairing(self, api, superuser_headers, monitor):
        device, printer_id = monitor
        device.check_code = "rotated-check-code"
        path = f"printers/{printer_id}/diagnostics"
        failed = await read(api, superuser_headers, path)
        assert failed["ok"] is False
        assert failed["checks"][-1]["code"] == "provider_authentication_failed"
        assert device.serial not in str(failed)
        assert device.check_code not in str(failed)

        changed = await api.patch(
            f"/api/v1/printers/{printer_id}",
            json={"flashforge_check_code": device.check_code},
            headers=superuser_headers,
        )
        assert changed.status_code == 200
        assert device.check_code not in changed.text
        recovered = await read(api, superuser_headers, path)
        assert recovered["ok"] is True
        assert device.check_code not in str(recovered)
        assert device.serial not in str(recovered)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("monitor", ["ad5x"], indirect=True)
    async def test_keeps_reported_weight_as_an_estimate(
        self, api, superuser_headers, monitor
    ):
        device, printer_id = monitor
        printing = await observed_job(api, superuser_headers, printer_id, "printing")
        assert printing["external_current_layer"] == 95
        fleet = await read(api, superuser_headers, "fleet/summary")
        assert fleet["printers"][0]["remaining_minutes"] == 422
        device.detail.update(status="completed", printProgress=1, printDuration=62000)
        completed = await observed_job(api, superuser_headers, printer_id, "completed")
        assert completed["id"] == printing["id"]
        stats = await read(api, superuser_headers, "models/stats/prints")
        assert stats["total_filament_g"] == pytest.approx(153.27)
        assert stats["data_coverage"]["slicer_filament"] == 1
        assert stats["data_coverage"]["recorded_filament"] == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("monitor", ["ad5x"], indirect=True)
    async def test_drops_an_unconfirmed_estimate(self, api, superuser_headers, monitor):
        device, printer_id = monitor
        await observed_job(api, superuser_headers, printer_id, "printing")
        del device.detail["estimatedRightWeight"]
        device.detail.update(status="completed", printProgress=1)
        await observed_job(api, superuser_headers, printer_id, "completed")
        stats = await read(api, superuser_headers, "models/stats/prints")
        assert stats["total_filament_g"] is None
        assert stats["data_coverage"]["slicer_filament"] == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("monitor", ["creator5"], indirect=True)
    async def test_ignores_previous_completion(self, api, superuser_headers, monitor):
        device, printer_id = monitor
        async with asyncio.timeout(10):
            while device.requests < 2:
                await asyncio.sleep(0.05)
        assert await read(api, superuser_headers, f"printers/{printer_id}/jobs") == []
