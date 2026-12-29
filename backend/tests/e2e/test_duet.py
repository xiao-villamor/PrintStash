"""Observe a DSF print without importing a simulation or a prior result."""

import asyncio

import pytest
import pytest_asyncio
from printstash_core_testkit.mock_duet import create_app
from pydantic import SecretStr

from app.core.config import settings
from app.main import app
from tests.e2e._native_monitors import observed_job, read
from tests.fakes.server import start_server


@pytest_asyncio.fixture
async def monitor(api, superuser_headers, request):
    emulator, device = create_app()
    device.set_state(getattr(request, "param", "processing"))
    server = start_server(emulator)
    try:
        registered = await api.post(
            "/api/v1/printers",
            headers=superuser_headers,
            json={
                "name": "Workshop Duet",
                "provider": "duet",
                "duet_url": server.base_url,
            },
        )
        assert registered.status_code == 201, registered.text
        async with asyncio.timeout(10):
            while device.requests < 2 or device.sessions:
                await asyncio.sleep(0.05)
        yield device, registered.json()["id"]
    finally:
        await app.state.printer_hub.stop_all()
        server.stop()


class TestDuet:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("ending", "outcome", "state", "duration"),
        [
            ("stopping", "completed", "completed", 210),
            ("cancelling", "cancelled", "cancelled", 120),
            ("stopping", "aborted", "failed", 120),
        ],
    )
    async def test_records_the_reported_result(
        self, api, superuser_headers, monitor, ending, outcome, state, duration
    ):
        device, printer_id = monitor
        printing = await observed_job(api, superuser_headers, printer_id, "printing")
        assert printing["external_current_layer"] == 10
        assert printing["external_total_layers"] == 40
        fleet = await read(api, superuser_headers, "fleet/summary")
        assert fleet["printers"][0]["remaining_minutes"] == 2

        device.set_state("paused")
        paused = await observed_job(api, superuser_headers, printer_id, "paused")
        assert paused["id"] == printing["id"]
        device.set_state(ending)
        seen = device.requests
        async with asyncio.timeout(10):
            while device.requests <= seen:
                await asyncio.sleep(0.05)
        device.set_state(outcome)
        result = await observed_job(api, superuser_headers, printer_id, state)
        assert result["id"] == printing["id"]
        assert result["actual_duration_s"] == duration
        assert not device.sessions

    @pytest.mark.asyncio
    @pytest.mark.parametrize("monitor", ["completed"], indirect=True)
    async def test_ignores_a_stale_completed_file(
        self, api, superuser_headers, monitor
    ):
        device, printer_id = monitor
        assert await read(api, superuser_headers, f"printers/{printer_id}/jobs") == []
        assert not device.sessions

    @pytest.mark.asyncio
    @pytest.mark.parametrize("monitor", ["simulating"], indirect=True)
    async def test_ignores_a_simulation(self, api, superuser_headers, monitor):
        device, printer_id = monitor
        assert await read(api, superuser_headers, f"printers/{printer_id}/jobs") == []
        assert not device.sessions

    @pytest.mark.asyncio
    async def test_a_cancel_leaves_one_print(
        self, api, superuser_headers, monkeypatch, monitor
    ):
        device, printer_id = monitor
        device.macro_seconds = device.late_result_seconds = 2.5
        printer = await read(api, superuser_headers, f"printers/{printer_id}")
        monkeypatch.setitem(
            settings.frozen.native_printer_queues,
            f"duet:{printer_id}:{printer['duet_url']}",
            SecretStr("enabled"),
        )
        await observed_job(api, superuser_headers, printer_id, "printing")

        cancelled = await api.post(
            f"/api/v1/printers/{printer_id}/cancel", headers=superuser_headers
        )

        assert cancelled.status_code == 200, cancelled.text
        seen = device.requests
        async with asyncio.timeout(15):
            while device.requests < seen + 3:
                await asyncio.sleep(0.05)
        await observed_job(api, superuser_headers, printer_id, "cancelled")
        assert device.codes == ["M25", "M0"]
