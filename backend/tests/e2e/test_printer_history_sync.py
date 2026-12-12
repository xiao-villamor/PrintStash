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

import time
from contextlib import ExitStack
from datetime import timedelta

import pytest
from sqlmodel import select

from app.core.time import utcnow
from app.db.models import PrinterStatus, PrintJob
from app.modules.administration import runtime_config
from app.modules.printing import history_sync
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
            history_sync.request_for(printer.id)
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

            history_sync.request_for(printer.id)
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
