"""Exercise UltiMaker and RaiseTouch LAN monitoring through the running application."""

import asyncio
from datetime import timedelta

import pytest
import pytest_asyncio
from fastapi import Response
from printstash_core_testkit import mock_raise3d, mock_ultimaker
from pydantic import SecretStr

from app.core.config import settings
from app.core.time import utcnow
from app.db.models import PrinterProvider, PrintJob
from app.main import app
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import build_provider_registry
from app.modules.storage.storage_backend.runtime import get_backend
from tests.e2e._native_monitors import observed_job, read
from tests.factories import a_gcode_artifact, build_printer, content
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
        device.status = "busy"
        before = device.requests
        async with asyncio.timeout(10):
            while device.requests < before + 5:
                await asyncio.sleep(0.05)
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

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "scenario", ["controls", "lost_reply", "completed", "occupied"]
    )
    async def test_queues_raisetouch(
        self, api, superuser_headers, e2e_db, monkeypatch, scenario
    ):
        emulator, device = mock_raise3d.create_app(allow_writes=True)
        device.status = "idle"

        @emulator.middleware("http")
        async def change_state(request, call_next):
            response = await call_next(request)
            if scenario == "lost_reply" and request.url.path.endswith("/newjob/set"):
                return Response(b"{")
            if scenario == "occupied" and request.url.path.endswith("/upload"):
                device.status = "paused"
            return response

        server = start_server(emulator)
        try:
            printer = build_printer(
                e2e_db,
                provider=PrinterProvider.RAISE3D,
                raise3d_url=server.base_url,
                raise3d_password=device.password,
            )
            key = f"raise3d:{printer.id}:{server.base_url}"
            monkeypatch.setitem(
                settings.frozen.native_printer_queues, key, SecretStr("enabled")
            )
            revision = a_gcode_artifact(e2e_db, "native")
            get_backend().write_bytes(content.gcode(), revision.path)
            path = f"/api/v1/printers/{printer.id}"
            detail = await api.get(path, headers=superuser_headers)
            assert detail.json()["capabilities"]["can_start"]
            result = await api.post(
                "/api/v1/fleet/queue",
                headers=superuser_headers,
                json={"file_id": revision.id, "printer_id": printer.id},
            )
            assert result.status_code == 201, result.text
            await dispatch_next(build_provider_registry())
            job_id = result.json()["id"]
            if scenario == "occupied":
                assert device.status == "paused"
                assert device.starts == 0
                return
            assert device.status == "running"
            assert device.uploaded == content.gcode()
            assert device.starts == 1
            if scenario == "lost_reply":
                assert (
                    e2e_db.get_one(PrintJob, job_id, populate_existing=True).error
                    == "dispatch_outcome_unknown"
                )
                assert await dispatch_next(build_provider_registry()) is None
                retry = await api.post(
                    f"/api/v1/fleet/queue/{job_id}/retry", headers=superuser_headers
                )
                assert retry.status_code == 400
                assert device.starts == 1
                return
            if scenario == "completed":
                await app.state.printer_hub.start_all()
                assert (
                    await observed_job(api, superuser_headers, printer.id, "printing")
                )["id"] == job_id
                device.status = "completed"
                assert (
                    await observed_job(api, superuser_headers, printer.id, "completed")
                )["id"] == job_id
                assert (
                    e2e_db.get_one(
                        PrintJob, job_id, populate_existing=True
                    ).operator_gate_state.value
                    == "pending"
                )
                assert (await read(api, superuser_headers, "models/stats/prints"))[
                    "total_prints"
                ] == 1
                return
            for action, state in [
                ("pause", "paused"),
                ("resume", "running"),
                ("cancel", "stopped"),
            ]:
                response = await api.post(f"{path}/{action}", headers=superuser_headers)
                assert response.is_success, response.text
                assert device.status == state
            assert device.starts == 1
        finally:
            await app.state.printer_hub.stop_all()
            server.stop()

    @pytest.mark.asyncio
    async def test_a_finished_view_on_raisetouch_receives_no_file(
        self, api, superuser_headers, e2e_db, monkeypatch
    ):
        emulator, device = mock_raise3d.create_app(allow_writes=True)
        device.status = "completed"
        server = start_server(emulator)
        try:
            printer = build_printer(
                e2e_db,
                provider=PrinterProvider.RAISE3D,
                raise3d_url=server.base_url,
                raise3d_password=device.password,
            )
            monkeypatch.setitem(
                settings.frozen.native_printer_queues,
                f"raise3d:{printer.id}:{server.base_url}",
                SecretStr("enabled"),
            )
            revision = a_gcode_artifact(e2e_db, "native")
            get_backend().write_bytes(content.gcode(), revision.path)
            queued = await api.post(
                "/api/v1/fleet/queue",
                headers=superuser_headers,
                json={"file_id": revision.id, "printer_id": printer.id},
            )
            assert queued.status_code == 201, queued.text

            assert await dispatch_next(build_provider_registry()) is None
            assert (device.uploaded, device.starts) == (b"", 0)

            device.status = "idle"
            job_id = queued.json()["id"]
            assert await dispatch_next(build_provider_registry()) == job_id
            assert (device.uploaded, device.starts) == (content.gcode(), 1)
        finally:
            server.stop()

    @pytest.mark.asyncio
    async def test_dispatches_paired_ultimaker(
        self, api, superuser_headers, e2e_db, monkeypatch
    ):
        emulator, device = mock_ultimaker.create_app()
        device.status = "idle"

        server = start_server(emulator)
        try:
            printer = build_printer(
                e2e_db,
                provider=PrinterProvider.ULTIMAKER,
                ultimaker_url=server.base_url,
            )
            key = f"ultimaker:{printer.id}:{server.base_url}"
            monkeypatch.setitem(
                settings.frozen.native_printer_queues, key, SecretStr("user:secret")
            )
            revision = a_gcode_artifact(e2e_db, "paired")
            get_backend().write_bytes(content.gcode(), revision.path)
            result = await api.post(
                f"/api/v1/printers/{printer.id}/send",
                headers=superuser_headers,
                json={"file_id": revision.id, "start_print": False},
            )
            assert result.status_code == 409, result.text
            assert not device.submissions
            result = await api.post(
                "/api/v1/fleet/queue",
                headers=superuser_headers,
                json={"file_id": revision.id, "printer_id": printer.id},
            )
            assert result.status_code == 201, result.text
            assert await dispatch_next(build_provider_registry()) == result.json()["id"]
            assert device.submissions == [content.gcode()]
            assert (
                e2e_db.get_one(
                    PrintJob, result.json()["id"], populate_existing=True
                ).error
                is None
            )
            device.advance()
            for action, state in [
                ("pause", "paused"),
                ("resume", "printing"),
                ("cancel", "aborted"),
            ]:
                response = await api.post(
                    f"/api/v1/printers/{printer.id}/{action}", headers=superuser_headers
                )
                assert response.is_success, response.text
                device.advance()
                assert device.status == state
            assert device.controls == ["pause", "print", "abort"]
        finally:
            await app.state.printer_hub.stop_all()
            server.stop()
