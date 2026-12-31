"""A stock Creality print should produce one result with the device counters.

A queued start is sent once to a printer that demands heartbeats, and never to one
whose filament station PrintStash cannot direct.
"""

import asyncio
from datetime import datetime

import httpx
import pytest
import pytest_asyncio
from printstash_core.printers import native_queue
from printstash_core_testkit.mock_creality import create_app
from pydantic import SecretStr

from app.core.config import settings
from app.db.models import Printer, PrinterProvider, PrintJob, PrintJobState
from app.db.session import get_session_factory
from app.main import app
from app.modules.printing import history_sync
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import build_provider_registry
from app.modules.storage.storage_backend.runtime import get_backend
from tests.e2e._native_monitors import observed_job, read
from tests.factories import a_gcode_artifact, build_printer
from tests.fakes.server import start_server


@pytest_asyncio.fixture
async def monitor(api, superuser_headers, request):
    emulator, device = create_app(request.param)
    server = start_server(emulator)
    try:
        registered = await api.post(
            "/api/v1/printers",
            headers=superuser_headers,
            json={
                "name": "Workshop K1C",
                "provider": "creality_lan",
                "creality_url": f"ws://127.0.0.1:{server.port}",
            },
        )
        assert registered.status_code == 201, registered.text
        async with asyncio.timeout(10):
            while device.connections < 2:
                await asyncio.sleep(0.05)
        yield device, registered.json()["id"]
    finally:
        await app.state.printer_hub.stop_all()
        server.stop()


class TestCrealityLan:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("monitor", "outcome", "seconds", "millimetres"),
        [
            ("finish", "completed", 1972, 3984),
            ("runout", "cancelled", 122, 102),
        ],
        indirect=["monitor"],
    )
    async def test_records_only_confirmed_outcomes(
        self, api, superuser_headers, e2e_db, monitor, outcome, seconds, millimetres
    ):
        device, printer_id = monitor
        printing = await observed_job(api, superuser_headers, printer_id, "printing")
        assert printing["provider_job_id"] == "123"
        assert printing["remote_filename"] == "demo0.gcode"
        while device.advance():
            if device.frames[device.position].get("state") == 5:
                paused = await observed_job(
                    api, superuser_headers, printer_id, "paused"
                )
                assert paused["id"] == printing["id"]
        result = await observed_job(api, superuser_headers, printer_id, outcome)
        assert result["id"] == printing["id"]
        assert result["actual_duration_s"] == seconds
        job = e2e_db.get(PrintJob, result["id"])
        assert job.filament_used_mm == millimetres
        assert job.filament_used_g is None
        stats = await read(api, superuser_headers, "models/stats/prints")
        assert stats["total_prints"] == int(outcome == "completed")
        assert stats["outcomes"]["cancelled"] == int(outcome == "cancelled")
        assert stats["outcomes"]["failed"] == 0
        assert stats["data_coverage"]["recorded_filament"] == 0
        assert device.commands == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("monitor", ["finish"], indirect=True)
    async def test_does_not_complete_on_progress_alone(
        self, api, superuser_headers, monitor
    ):
        device, printer_id = monitor
        await observed_job(api, superuser_headers, printer_id, "printing")
        while device.frames[device.position].get("printProgress") != 100:
            assert device.advance()
        async with asyncio.timeout(10):
            while True:
                fleet = await read(api, superuser_headers, "fleet/summary")
                (printer,) = fleet["printers"]
                if printer["progress"] == 1:
                    break
                await asyncio.sleep(0.05)
        assert printer["status"] == "printing"
        active = await observed_job(api, superuser_headers, printer_id, "printing")
        assert active["finished_at"] is None
        assert device.commands == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("monitor", ["start"], indirect=True)
    async def test_ignores_previous_cancellation(self, api, superuser_headers, monitor):
        device, printer_id = monitor
        assert await read(api, superuser_headers, f"printers/{printer_id}/jobs") == []
        while device.advance():
            pass
        printing = await observed_job(api, superuser_headers, printer_id, "printing")
        assert printing["provider_job_id"] == "124"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("monitor", ["k2-pro"], indirect=True)
    async def test_accepts_a_late_job_id(self, api, superuser_headers, monitor):
        device, printer_id = monitor
        while device.frames[device.position].get("state") != 1:
            assert device.advance()
        first = await observed_job(api, superuser_headers, printer_id, "printing")
        assert first["provider_job_id"] is None
        assert first["remote_filename"] == "demo1.gcode"
        while device.advance():
            pass
        finished = await observed_job(api, superuser_headers, printer_id, "completed")
        assert finished["id"] == first["id"]
        assert finished["provider_job_id"] == "124"
        assert device.commands == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("monitor", ["finish"], indirect=True)
    async def test_records_the_print_of_a_printer_that_demands_heartbeats(
        self, api, superuser_headers, monitor
    ):
        device, printer_id = monitor
        device.heartbeat_seconds = 0.2
        await app.state.printer_hub.stop_all()
        await app.state.printer_hub.start_all()
        await observed_job(api, superuser_headers, printer_id, "printing")
        async with asyncio.timeout(10):
            while device.heartbeats_answered < 5 and not device.dropped:
                await asyncio.sleep(0.05)
        while device.advance():
            pass

        await observed_job(api, superuser_headers, printer_id, "completed")

        assert device.dropped == 0
        assert device.commands == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("monitor", ["k2-pro"], indirect=True)
    async def test_a_cancel_before_the_job_id_leaves_one_print(
        self, api, superuser_headers, monkeypatch, monitor
    ):
        device, printer_id = monitor
        printer = await read(api, superuser_headers, f"printers/{printer_id}")
        monkeypatch.setitem(
            settings.frozen.native_printer_queues,
            f"creality_lan:{printer_id}:{printer['creality_url']}",
            SecretStr("enabled"),
        )
        while device.frames[device.position].get("state") != 1:
            assert device.advance()
        first = await observed_job(api, superuser_headers, printer_id, "printing")
        assert first["provider_job_id"] is None

        cancelling = asyncio.create_task(
            api.post(f"/api/v1/printers/{printer_id}/cancel", headers=superuser_headers)
        )
        async with asyncio.timeout(10):
            while not device.controls:
                await asyncio.sleep(0.05)
        await asyncio.sleep(0.5)
        device.frames.insert(device.position + 1, {"printId": "124"})
        assert device.advance()
        await asyncio.sleep(1)
        while device.advance():
            pass

        assert (await cancelling).status_code == 200
        cancelled = await observed_job(api, superuser_headers, printer_id, "cancelled")
        assert cancelled["id"] == first["id"]


class TestHistory:
    """The printer's own history completes what PrintStash saw, and adds no copy."""

    @pytest.fixture
    def sync(self, e2e_db, work_engine):
        """Read the history from before the emulator's fixed dates."""

        def run(printer_id: int) -> None:
            printer = e2e_db.get(Printer, printer_id)
            printer.created_at = datetime(2023, 1, 1)
            e2e_db.add(printer)
            e2e_db.commit()
            history_sync.request_for(get_session_factory(), printer_id)
            work_engine.drain()

        return run

    @pytest.mark.asyncio
    @pytest.mark.parametrize("monitor", ["finish"], indirect=True)
    async def test_a_watched_print_is_not_recorded_twice(
        self, api, superuser_headers, monitor, sync
    ):
        device, printer_id = monitor
        first = await observed_job(api, superuser_headers, printer_id, "printing")
        while device.advance():
            pass
        await observed_job(api, superuser_headers, printer_id, "completed")
        device.printed(
            "demo0.gcode", 1700000000, seconds=1972, millimetres=3984, finished=True
        )

        await asyncio.to_thread(sync, printer_id)

        assert device.history_requests >= 1
        job = await observed_job(api, superuser_headers, printer_id, "completed")
        assert (job["id"], job["provider_job_id"]) == (first["id"], "123")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("monitor", ["finish"], indirect=True)
    async def test_a_print_that_ended_out_of_sight_gets_its_result(
        self, api, superuser_headers, e2e_db, monitor, sync
    ):
        device, printer_id = monitor
        first = await observed_job(api, superuser_headers, printer_id, "printing")
        await app.state.printer_hub.stop_all()
        while device.advance():
            pass
        device.printed(
            "demo0.gcode", 1700000000, seconds=1972, millimetres=3984, finished=True
        )

        await asyncio.to_thread(sync, printer_id)

        job = await observed_job(api, superuser_headers, printer_id, "completed")
        assert (job["id"], job["actual_duration_s"]) == (first["id"], 1972)


class TestQueuedStart:
    @pytest.fixture
    def queued(self, api, superuser_headers, e2e_db, monkeypatch):
        """Queue one job for an idle stock printer that takes uploads."""
        monkeypatch.setattr(
            native_queue,
            "poll_transport",
            lambda _transport: httpx.MockTransport(
                lambda _request: httpx.Response(200)
            ),
        )
        emulator, device = create_app("k2")
        device.heartbeat_seconds = 0.2
        server = start_server(emulator)

        async def queue() -> int:
            url = f"ws://127.0.0.1:{server.port}"
            printer = build_printer(
                e2e_db, provider=PrinterProvider.CREALITY_LAN, creality_url=url
            )
            monkeypatch.setitem(
                settings.frozen.native_printer_queues,
                f"creality_lan:{printer.id}:{url}",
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
            remote = response.json()["remote_filename"]
            device.files = [f"/usr/data/printer_data/gcodes/{remote}"]
            return response.json()["id"]

        yield device, queue
        server.stop()

    @pytest.mark.asyncio
    async def test_starts_the_uploaded_file_once(self, e2e_db, queued):
        device, queue = queued
        job_id = await queue()

        await dispatch_next(build_provider_registry())

        job = e2e_db.get_one(PrintJob, job_id, populate_existing=True)
        assert (job.state, job.error) == (PrintJobState.STARTED, None)
        assert device.starts == device.files

    @pytest.mark.asyncio
    async def test_holds_the_job_of_a_printer_with_a_cfs(
        self, api, superuser_headers, e2e_db, queued
    ):
        device, queue = queued
        device.cfs = True
        job_id = await queue()

        await dispatch_next(build_provider_registry())
        assert await dispatch_next(build_provider_registry()) is None

        waiting = await read(api, superuser_headers, "fleet/queue")
        (job,) = [row for row in waiting if row["id"] == job_id]
        assert (job["state"], job["hold_reason"]) == (
            "queued",
            "feed_mapping_unsupported",
        )
        assert device.starts == []
