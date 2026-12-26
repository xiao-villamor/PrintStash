"""Exercise UltiMaker and RaiseTouch LAN monitoring through the running application."""

import asyncio
from datetime import timedelta

import pytest
import pytest_asyncio
from printstash_core_testkit import mock_raise3d, mock_ultimaker

from app.core.time import utcnow
from app.main import app
from tests.e2e._native_monitors import observed_job, read
from tests.fakes.server import start_server


@pytest_asyncio.fixture
async def monitor(api, superuser_headers, request):
    provider = request.param
    emulator, device = {
        "raise3d": mock_raise3d.create_app,
        "ultimaker": mock_ultimaker.create_app,
    }[provider]()
    server = start_server(emulator)
    try:
        config = {
            "provider": provider,
            "name": "Workshop",
            f"{provider}_url": server.base_url,
        }
        if isinstance(device, mock_raise3d.Raise3DDevice):
            config["raise3d_password"] = device.password
        registered = await api.post(
            "/api/v1/printers", headers=superuser_headers, json=config
        )
        assert registered.status_code == 201, registered.text
        printer = registered.json()
        assert printer["capabilities"]["can_start"] is False
        assert printer["capabilities"]["can_upload"] is False
        yield device, printer["id"]
    finally:
        await app.state.printer_hub.stop_all()
        server.stop()


async def _live_status(api, headers, printer_id):
    async with asyncio.timeout(10):
        while True:
            status = await read(api, headers, f"printers/{printer_id}/status")
            if status["snapshot"]:
                return status["snapshot"]
            await asyncio.sleep(0.05)


class TestHttpMonitors:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("monitor", ["ultimaker"], indirect=True)
    async def test_resolves_an_unseen_ending_from_history(
        self, api, superuser_headers, monitor, work_engine
    ):
        device, printer_id = monitor
        job = await observed_job(api, superuser_headers, printer_id, "printing")
        started = utcnow() - timedelta(minutes=21)
        work_engine.drain()
        device.status = "idle"
        path = f"printers/{printer_id}/jobs"
        async with asyncio.timeout(12):
            while True:
                [current] = await read(api, superuser_headers, path)
                if current["finished_at"]:
                    break
                await asyncio.sleep(0.1)
        assert current["error"] == "provider_job_disappeared"
        detail = f"models/stats/prints/printers/{printer_id}?period=7d"
        totals = (await read(api, superuser_headers, detail))["totals"]
        assert (totals["completed"], totals["cancelled"], totals["failed"]) == (0, 0, 0)
        dashboard = await read(api, superuser_headers, "models/stats/prints")
        assert dashboard["total_prints"] == 0
        assert dashboard["outcomes"] == {"failed": 0, "cancelled": 0}
        device.load_history()
        device.history.insert(
            0,
            {
                "uuid": job["provider_job_id"],
                "name": "renamed.gcode",
                "datetime_started": started.isoformat(),
                "datetime_finished": utcnow().isoformat(),
                "time_elapsed": 1261.0,
                "result": "Finished",
            },
        )
        work_engine.drain()
        [resolved] = await read(api, superuser_headers, path)
        assert resolved["id"] == job["id"]
        assert resolved["state"] == "completed"
        assert resolved["error"] is None
        assert resolved["actual_duration_s"] == 1261
        totals = (await read(api, superuser_headers, detail))["totals"]
        assert (totals["completed"], totals["cancelled"], totals["failed"]) == (1, 0, 0)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("monitor", ["raise3d"], indirect=True)
    @pytest.mark.parametrize(
        ("ending", "state"), [("completed", "completed"), ("stopped", "cancelled")]
    )
    async def test_tracks_a_raisetouch_session(
        self, api, superuser_headers, monitor, ending, state
    ):
        device, printer_id = monitor
        printing = await observed_job(api, superuser_headers, printer_id, "printing")
        assert printing["external_current_layer"] == 6
        assert printing["external_total_layers"] == 43
        live = await _live_status(api, superuser_headers, printer_id)
        assert live["print_stats"]["total_duration"] == 444
        assert "TESTSERIAL" not in repr(printing)
        assert printing["progress"] == pytest.approx(0.011019070148468018)
        fleet = await read(api, superuser_headers, "fleet/summary")
        assert fleet["printers"][0]["remaining_minutes"] == 55
        device.status = "paused"
        paused = await observed_job(api, superuser_headers, printer_id, "paused")
        assert paused["id"] == printing["id"]
        assert device.logins == 1
        device.tokens.clear()
        device.status = ending
        result = await observed_job(api, superuser_headers, printer_id, state)
        assert result["id"] == printing["id"]
        assert result["actual_duration_s"] == (3689 if ending == "completed" else 444)
        assert device.logins == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize("monitor", ["ultimaker"], indirect=True)
    @pytest.mark.parametrize(
        ("ending", "state"),
        [
            ("finished", "completed"),
            ("aborted", "cancelled"),
            ("failed", "failed"),
        ],
    )
    async def test_waits_for_an_ultimaker_result(
        self, api, superuser_headers, monitor, ending, state
    ):
        device, printer_id = monitor
        printing = await observed_job(api, superuser_headers, printer_id, "printing")
        live = await _live_status(api, superuser_headers, printer_id)
        assert live["print_stats"]["total_duration"] == 1085
        assert printing["progress"] == pytest.approx(0.25226004420178255)
        device.status = "paused"
        paused = await observed_job(api, superuser_headers, printer_id, "paused")
        assert paused["id"] == printing["id"]
        device.status = "wait_cleanup"
        before = device.requests
        async with asyncio.timeout(12):
            while device.requests < before + 4:
                await asyncio.sleep(0.05)
        [current] = await read(api, superuser_headers, f"printers/{printer_id}/jobs")
        assert current["finished_at"] is None
        stats = await read(api, superuser_headers, "models/stats/prints")
        assert stats["total_prints"] == 0
        device.status = ending
        result = await observed_job(api, superuser_headers, printer_id, state)
        assert result["id"] == printing["id"]
        stats = await read(api, superuser_headers, "models/stats/prints")
        assert stats["total_prints"] == int(ending == "finished")
