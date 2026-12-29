"""An observed Flashforge print reaches the fleet and Statistics over the real LAN adapter.

A queued print counts as started once the printer shows it. A printer can accept a
start and ignore it, and that job must hold the printer instead of looking started.
"""

import asyncio

import pytest
import pytest_asyncio
from printstash_core.printers import native_queue
from printstash_core_testkit.mock_flashforge import StartAnswer, create_app
from pydantic import SecretStr

from app.core.config import settings
from app.db.models import (
    PrinterDispatchLease,
    PrinterProvider,
    PrintJob,
    PrintJobState,
)
from app.main import app
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import build_provider_registry
from app.modules.storage.storage_backend.runtime import get_backend
from tests.e2e._native_monitors import observed_job, read
from tests.factories import a_gcode_artifact, build_printer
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


class TestQueuedStart:
    @pytest.fixture
    def queued(self, api, superuser_headers, e2e_db, monkeypatch):
        """Queue one job for an idle printer that answers a start this way."""
        monkeypatch.setattr(native_queue, "_FLASHFORGE_START_S", 1)
        emulator, device = create_app()
        device.detail = {"status": "ready"}
        server = start_server(emulator)

        async def queue(answer: StartAnswer) -> PrintJob:
            device.start_answer = answer
            printer = build_printer(
                e2e_db,
                provider=PrinterProvider.FLASHFORGE,
                flashforge_url=server.base_url,
                flashforge_serial=device.serial,
                flashforge_check_code=device.check_code,
            )
            monkeypatch.setitem(
                settings.frozen.native_printer_queues,
                f"flashforge:{printer.id}:{server.base_url}",
                SecretStr("enabled"),
            )
            artifact = a_gcode_artifact(e2e_db, "Bracket")
            get_backend().write_bytes(b"G28\n", artifact.path)
            response = await api.post(
                "/api/v1/fleet/queue",
                headers=superuser_headers,
                json={"file_id": artifact.id, "printer_id": printer.id},
            )
            assert response.status_code == 201, response.text
            await dispatch_next(build_provider_registry())
            return e2e_db.get_one(
                PrintJob, response.json()["id"], populate_existing=True
            )

        yield device, queue
        server.stop()

    @pytest.mark.asyncio
    async def test_records_a_start_the_printer_shows(self, e2e_db, queued):
        device, queue = queued

        job = await queue(StartAnswer.PRINTS)

        assert (job.state, job.error) == (PrintJobState.STARTED, None)
        assert device.starts == [job.remote_filename]
        assert e2e_db.get(PrinterDispatchLease, job.printer_id) is None

    @pytest.mark.asyncio
    async def test_holds_the_printer_after_an_ignored_start(
        self, api, superuser_headers, e2e_db, queued
    ):
        device, queue = queued

        job = await queue(StartAnswer.IGNORES)

        assert (job.state, job.error, job.retryable) == (
            PrintJobState.FAILED,
            "dispatch_outcome_unknown",
            False,
        )
        assert e2e_db.get(PrinterDispatchLease, job.printer_id) is not None
        retry = await api.post(
            f"/api/v1/fleet/queue/{job.id}/retry", headers=superuser_headers
        )
        assert retry.status_code == 400
        assert await dispatch_next(build_provider_registry()) is None
        assert device.starts == [job.remote_filename]

        resolved = await api.post(
            f"/api/v1/fleet/queue/{job.id}/resolve-dispatch",
            headers=superuser_headers,
            json={"resolution": "did_not_print"},
        )

        assert resolved.status_code == 200, resolved.text
        e2e_db.expire_all()
        assert e2e_db.get(PrinterDispatchLease, job.printer_id) is None

    @pytest.mark.asyncio
    async def test_frees_the_printer_after_a_refused_start(self, e2e_db, queued):
        _, queue = queued

        job = await queue(StartAnswer.REFUSES)

        assert (job.state, job.error) == (
            PrintJobState.FAILED,
            "provider_command_rejected",
        )
        assert e2e_db.get(PrinterDispatchLease, job.printer_id) is None
