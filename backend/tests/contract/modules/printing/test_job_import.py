"""Moonraker history import against the Moonraker + Spoolman emulator.

Activate a spool through Moonraker over HTTP and import the completed run.
The history payload identifies a provider and a number. Even a reachable
catalog entry with that number cannot prove which inventory supplied it.
"""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest
from sqlmodel import Session, select

from app.db.models import FileType, PrintJob, PrintJobSpool, PrintSpoolRole
from app.modules.administration import runtime_config
from app.modules.printing import job_import
from app.modules.printing.moonraker import MoonrakerClient
from tests.factories import build_file, build_model, build_printer
from tests.fakes.mock_printer import create_app
from tests.fakes.server import RunningServer, start_server

REMOTE = "spool-report.gcode"


@pytest.fixture(autouse=True)
def _use_threaded_db(threaded_hub_db: None) -> None:
    """The importer writes from a worker thread, as it does in production."""


@pytest.fixture
def emulator():
    app, state = create_app(total_mm=800.0, total_seconds=10.0, print_seconds=0.5)
    running = start_server(app)
    try:
        yield running, state
    finally:
        running.stop()


def _print_to_completion(base_url: str) -> None:
    started = httpx.post(f"{base_url}/printer/print/start", params={"filename": REMOTE})
    assert started.status_code == 200
    deadline = time.time() + 10
    while time.time() < deadline:
        # The emulator latches completion, and records history, on a status read.
        status = httpx.get(
            f"{base_url}/printer/objects/query", params={"print_stats": ""}
        )
        if status.json()["result"]["status"]["print_stats"]["state"] == "complete":
            return
        time.sleep(0.05)
    raise AssertionError("the emulated print never completed")


def _import(db_session: Session, running: RunningServer) -> PrintJob:
    model = build_model(db_session, name="Spool report", slug="spool-report")
    build_file(db_session, model, filename=REMOTE, file_type=FileType.GCODE)
    printer = build_printer(db_session, name="Emulated", moonraker_url=running.base_url)
    runtime_config.set_spoolman_config(
        db_session, base_url=f"{running.base_url}/spoolman"
    )
    runtime_config.set_spoolman_enabled(db_session, True)
    assert model.id is not None and printer.id is not None
    client = MoonrakerClient(running.base_url, None)
    asyncio.run(
        job_import.import_print_jobs_from_printer(
            model_id=model.id,
            printer_id=printer.id,
            client=client,
            capabilities=client.capabilities,
        )
    )
    db_session.expire_all()
    return db_session.exec(select(PrintJob).where(PrintJob.model_id == model.id)).one()


def _reported(
    db_session: Session, job: PrintJob
) -> list[tuple[str | None, int, str | None, int | None]]:
    rows = db_session.exec(
        select(PrintJobSpool)
        .where(PrintJobSpool.print_job_id == job.id)
        .where(PrintJobSpool.role == PrintSpoolRole.REPORTED)
    ).all()
    return [
        (row.provider, row.spool_id, row.spool_name, row.spool_filament_id)
        for row in rows
    ]


class TestReportedSpools:
    def test_a_run_records_the_spool_moonraker_reported(
        self, db_session: Session, emulator
    ) -> None:
        running, _state = emulator
        chosen = httpx.post(
            f"{running.base_url}/server/spoolman/spool_id", json={"spool_id": 1}
        )
        assert chosen.status_code == 200
        _print_to_completion(running.base_url)
        catalog = httpx.get(f"{running.base_url}/spoolman/api/v1/spool/1")
        assert catalog.status_code == 200
        filament = catalog.json()["filament"]
        assert (filament["id"], filament["name"]) == (1, "Mock PLA Black")

        job = _import(db_session, running)

        assert _reported(db_session, job) == [("spoolman", 1, None, None)]

    def test_a_run_without_an_active_spool_reports_none(
        self, db_session: Session, emulator
    ) -> None:
        running, _state = emulator
        _print_to_completion(running.base_url)

        job = _import(db_session, running)

        assert _reported(db_session, job) == []


class TestActiveSpool:
    def test_the_active_spool_is_loaded_on_the_printer(self, emulator) -> None:
        running, _state = emulator
        client = MoonrakerClient(running.base_url, None)

        before = asyncio.run(client.query_status())
        httpx.post(f"{running.base_url}/server/spoolman/spool_id", json={"spool_id": 1})
        after = asyncio.run(client.query_status())

        [empty] = before["result"]["status"]["material_slots"]
        [loaded] = after["result"]["status"]["material_slots"]
        assert (empty["state"], empty["external_spool_id"]) == ("unknown", None)
        assert (loaded["state"], loaded["external_spool_id"]) == ("loaded", 1)

    def test_an_unknown_spool_is_refused(self, emulator) -> None:
        running, state = emulator

        refused = httpx.post(
            f"{running.base_url}/server/spoolman/spool_id", json={"spool_id": 99}
        )

        assert refused.status_code == 400
        assert state.active_spool_id is None
