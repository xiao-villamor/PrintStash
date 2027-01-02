"""E2E: a print the printer ran unwatched still reaches Statistics.

Live tracking records a run only while PrintStash watches the printer. Here
the printer runs a Library G-code file while PrintStash is not connected, the
way it does while PrintStash is stopped. When the printer comes online the hub
requests a history read; the ``printing.history_sync`` Job reads the
printer's own history over its real HTTP API and records the run, and the
printer's Statistics count it against the revision it printed, with the
spool Moonraker's Spoolman component reported for the run.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta

import pytest
from printstash_core.printers.creality_lan import CrealityLanClient
from printstash_core_testkit import mock_creality, mock_ultimaker
from sqlmodel import col, select

from app.core.time import utcnow
from app.db.models import PrinterProvider, PrinterStatus, PrintJob
from app.db.session import get_session_factory
from app.modules.administration import runtime_config
from app.modules.printing import history_sync, job_import
from app.modules.printing.printer_provider import MoonrakerProvider
from tests.factories import a_gcode_artifact, build_printer
from tests.fakes.mock_printer import create_app
from tests.fakes.server import start_server


def _run_to_completion(state, filename: str, timeout: float = 10.0) -> None:
    state.start(filename)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        # Reading status is what latches the finished run into history.
        state.status()
        if state.history:
            return
        time.sleep(0.05)
    raise AssertionError("the emulator never finished its print")


class TestPrinterHistorySync:
    @pytest.mark.asyncio
    async def test_imports_older_ultimaker_prints_for_the_matching_model(
        self, api, superuser_headers, e2e_db
    ):
        artifact = a_gcode_artifact(e2e_db, "Sample")
        unrelated = a_gcode_artifact(e2e_db, "Other")
        emulator, device = mock_ultimaker.create_app()
        device.status = "idle"
        device.load_history()
        for job in device.history:
            job["name"] = artifact.original_filename
        server = start_server(emulator)
        try:
            printer = build_printer(
                e2e_db,
                provider=PrinterProvider.ULTIMAKER,
                ultimaker_url=server.base_url,
            )
            for model, count, imported in (
                (unrelated, 0, False),
                (artifact, 6, True),
                (artifact, 6, False),
            ):
                response = await api.post(
                    f"/api/v1/models/{model.model_id}/print-jobs/import-printer/{printer.id}",
                    headers=superuser_headers,
                )
                assert response.status_code == 200, response.text
                rows = response.json()
                assert len(rows) == count
                assert all(row["imported"] is imported for row in rows)
                assert all(row["matched_file_id"] == artifact.id for row in rows)
        finally:
            server.stop()
        e2e_db.expire_all()
        jobs = e2e_db.exec(
            select(PrintJob).where(PrintJob.printer_id == printer.id)
        ).all()
        assert len({job.provider_job_id for job in jobs}) == len(jobs) == 6
        assert all(job.file_id == artifact.id for job in jobs)

    @pytest.mark.asyncio
    async def test_recovers_creality_prints_once(
        self, api, superuser_headers, e2e_db, work_engine
    ):
        artifact = a_gcode_artifact(e2e_db, "Bracket")
        emulator, device = mock_creality.create_app("k2-plus")
        yesterday = int((utcnow() - timedelta(days=1)).replace(tzinfo=UTC).timestamp())
        device.printed(
            "earlier.gcode",
            yesterday - 5 * 86400,
            seconds=600,
            millimetres=900,
            finished=True,
        )
        device.printed(
            artifact.original_filename,
            yesterday,
            seconds=5400,
            millimetres=8120.5,
            finished=True,
        )
        device.printed("clip.gcode", yesterday + 7200, seconds=240, millimetres=310.25)
        device.printed("lid.gcode", yesterday + 10800)
        server = start_server(emulator)
        try:
            printer = build_printer(
                e2e_db,
                name="Workshop K1C",
                provider=PrinterProvider.CREALITY_LAN,
                creality_url=f"ws://127.0.0.1:{server.port}",
                created_at=utcnow() - timedelta(days=2),
            )
            for _ in range(2):
                history_sync.request_for(get_session_factory(), printer.id)
                await asyncio.to_thread(work_engine.drain)
            response = await api.get(
                f"/api/v1/models/stats/prints/printers/{printer.id}",
                headers=superuser_headers,
                params={"period": "7d"},
            )
        finally:
            server.stop()

        assert response.status_code == 200, response.text
        totals = response.json()["totals"]
        assert (totals["completed"], totals["cancelled"], totals["failed"]) == (1, 0, 0)
        assert device.history_requests == 2
        assert device.commands == 0
        e2e_db.expire_all()
        finished, stopped = e2e_db.exec(
            select(PrintJob)
            .where(PrintJob.printer_id == printer.id)
            .order_by(col(PrintJob.started_at))
        ).all()
        assert (finished.file_id, finished.actual_duration_s) == (artifact.id, 5400)
        assert (finished.filament_used_mm, finished.filament_used_g) == (8120.5, None)
        assert finished.finished_at - finished.started_at == timedelta(seconds=5400)
        assert (stopped.remote_filename, stopped.actual_duration_s) == (
            "clip.gcode",
            240,
        )
        assert stopped.error == "print_end_unexplained"

    @pytest.mark.asyncio
    async def test_a_creality_that_never_answers_fails_no_job(
        self, api, superuser_headers, e2e_db, work_engine, monkeypatch
    ):
        monkeypatch.setattr(
            CrealityLanClient,
            "from_config",
            lambda config: CrealityLanClient(config.base_url, timeout=0.5),
        )
        emulator, device = mock_creality.create_app("k2-plus")
        server = start_server(emulator)
        try:
            printer = build_printer(
                e2e_db,
                name="Workshop K1C",
                provider=PrinterProvider.CREALITY_LAN,
                creality_url=f"ws://127.0.0.1:{server.port}",
            )
            assert printer.id is not None
            history_sync.request_for(get_session_factory(), printer.id)
            await asyncio.to_thread(work_engine.drain)
        finally:
            server.stop()

        assert device.history_requests == 1
        response = await api.get(
            "/api/v1/jobs",
            headers=superuser_headers,
            params={"kind": "printing.history_sync", "include_system": True},
        )
        assert response.status_code == 200, response.text
        (job,) = response.json()
        assert (job["state"], job["error"]) == ("completed", None)
        assert job["result"]["error"] == "history_unsupported"

    @pytest.mark.asyncio
    async def test_recovers_ultimaker_outcomes_once(
        self, api, superuser_headers, e2e_db, work_engine, monkeypatch
    ):
        monkeypatch.setattr(history_sync, "PAGE_SIZE", 2)
        emulator, device = mock_ultimaker.create_app()
        device.status = "idle"
        device.load_history()
        server = start_server(emulator)
        try:
            printer = build_printer(
                e2e_db,
                name="Workshop S5",
                provider=PrinterProvider.ULTIMAKER,
                ultimaker_url=server.base_url,
                created_at=utcnow() - timedelta(days=2),
            )
            for _ in range(2):
                history_sync.request_for(get_session_factory(), printer.id)
                work_engine.drain()
            response = await api.get(
                f"/api/v1/models/stats/prints/printers/{printer.id}",
                headers=superuser_headers,
                params={"period": "7d"},
            )
        finally:
            server.stop()
        assert response.status_code == 200, response.text
        totals = response.json()["totals"]
        assert (totals["completed"], totals["cancelled"], totals["failed"]) == (4, 1, 1)
        e2e_db.expire_all()
        jobs = e2e_db.exec(
            select(PrintJob).where(PrintJob.printer_id == printer.id)
        ).all()
        assert len({job.provider_job_id for job in jobs}) == len(jobs) == 6
        assert all(
            job.filament_used_mm is None and job.filament_used_g is None for job in jobs
        )
        assert {job.provider_job_id: job.actual_duration_s for job in jobs} == {
            entry["uuid"]: entry["time_elapsed"]
            for entry in device.history
            if entry["result"]
        }

    @pytest.fixture
    def fractional_history(self):
        emulator, state = create_app(history_total_jobs=7.0)
        for job, start in [
            ("000008", 1729927669.608702),
            ("000009", 1729927669.6087022),
            ("00000A", 1729927669.6087022),
            ("00000B", 1729928000.0),
        ]:
            state.history.insert(
                0,
                {
                    "job_id": job,
                    "filename": "cube.gcode",
                    "start_time": start,
                    "status": "completed",
                    "end_time": start + 120,
                },
            )
        server = start_server(emulator)
        try:
            yield server.base_url
        finally:
            server.stop()

    @pytest.mark.asyncio
    async def test_reads_fractional_pages_for_model_import(
        self, fractional_history, monkeypatch
    ):
        monkeypatch.setattr(job_import, "HISTORY_PAGE_SIZE", 1)
        runs = await job_import.read_history(
            MoonrakerProvider(fractional_history), since=None, max_pages=6
        )
        assert [run.run_id for run in runs] == ["000008", "000009", "00000A", "00000B"]

    def test_resumes_fractional_pages_across_jobs(
        self, fractional_history, monkeypatch, e2e_db
    ):
        monkeypatch.setattr(history_sync, "MAX_PAGES", 1)
        monkeypatch.setattr(history_sync, "PAGE_SIZE", 1)
        printer = build_printer(
            e2e_db,
            name="SV06 ACE",
            provider_variant="sovol_sv06_ace",
            moonraker_url=fractional_history,
            created_at=datetime.fromtimestamp(1729927668, UTC).replace(tzinfo=None),
        )
        history_sync.request_for(get_session_factory(), printer.id)
        reports = [
            history_sync.sync_printer(printer.id, MoonrakerProvider.build)
            for _ in range(6)
        ]
        assert [report.error for report in reports] == [None] * 6
        assert [report.imported for report in reports] == [1, 1, 1, 1, 0, 0]
        assert [report.read for report in reports] == [1, 1, 1, 1, 0, 0]
        assert reports[-1].printer_total_runs == 7
        assert reports[-1].complete
        jobs = e2e_db.exec(
            select(PrintJob).where(PrintJob.printer_id == printer.id)
        ).all()
        assert sorted(job.provider_job_id for job in jobs) == [
            "000008",
            "000009",
            "00000A",
            "00000B",
        ]

    @pytest.mark.asyncio
    async def test_a_run_finished_while_unwatched_reaches_statistics(
        self, api, superuser_headers, e2e_db, work_engine
    ) -> None:
        emulator, state = create_app(total_seconds=600.0, print_seconds=0.3)
        running = start_server(emulator)
        try:
            printer = build_printer(
                e2e_db,
                name="Unwatched",
                moonraker_url=running.base_url,
                status=PrinterStatus.READY,
                created_at=utcnow() - timedelta(hours=1),
            )
            artifact = a_gcode_artifact(e2e_db, "unwatched")
            state.set_active_spool(12)
            _run_to_completion(state, artifact.original_filename)

            # What the hub does when the printer comes online.
            history_sync.request_for(get_session_factory(), printer.id)
            work_engine.drain()

            response = await api.get(
                f"/api/v1/models/stats/prints/printers/{printer.id}",
                headers=superuser_headers,
                params={"period": "7d"},
            )
            e2e_db.expire_all()
            [job] = (
                e2e_db.query(PrintJob).filter(PrintJob.printer_id == printer.id).all()
            )
            spools = await api.get(
                f"/api/v1/fleet/queue/{job.id}/spools", headers=superuser_headers
            )
        finally:
            running.stop()

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["totals"]["completed"] == 1
        [revision] = body["revisions"]
        assert revision["revision"]["file_id"] == artifact.id
        assert (job.source, job.provider_job_id) == ("printer_history", "000001")
        assert spools.status_code == 200, spools.text
        assert [
            (spool["provider"], spool["spool_id"])
            for spool in spools.json()["reported"]
        ] == [("spoolman", 12)]

    @pytest.mark.asyncio
    async def test_sync_exposes_reported_spool_as_numeric_evidence(
        self, api, superuser_headers, e2e_db, work_engine
    ) -> None:
        printer_app, printer_state = create_app(print_seconds=0.3)
        inventory_app, inventory_state = create_app()
        inventory_state.spools[1]["filament"].update(
            id=4, name="PLA Red", vendor={"id": 2, "name": "Other supplier"}
        )
        with ExitStack() as servers:
            moonraker = start_server(printer_app)
            servers.callback(moonraker.stop)
            other_inventory = start_server(inventory_app)
            servers.callback(other_inventory.stop)
            runtime_config.set_spoolman_config(
                e2e_db, base_url=f"{other_inventory.base_url}/spoolman"
            )
            runtime_config.set_spoolman_enabled(e2e_db, True)
            printer = build_printer(
                e2e_db,
                name="Unwatched",
                moonraker_url=moonraker.base_url,
                status=PrinterStatus.READY,
                created_at=utcnow() - timedelta(hours=1),
            )
            artifact = a_gcode_artifact(e2e_db, "unwatched")
            printer_state.set_active_spool(1)
            _run_to_completion(printer_state, artifact.original_filename)

            history_sync.request_for(get_session_factory(), printer.id)
            work_engine.drain()

            job = e2e_db.exec(
                select(PrintJob).where(PrintJob.printer_id == printer.id)
            ).one()
            spools = await api.get(
                f"/api/v1/fleet/queue/{job.id}/spools", headers=superuser_headers
            )

        assert spools.status_code == 200, spools.text
        assert spools.json()["reported"] == [
            {
                "provider": "spoolman",
                "spool_id": 1,
                "spool_name": None,
                "spool_filament_id": None,
            }
        ]
