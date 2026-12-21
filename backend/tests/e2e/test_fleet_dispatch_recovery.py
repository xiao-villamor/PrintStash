"""A queued print whose dispatcher cannot record what the printer did.

The printer is an emulator on loopback and counts every start it receives. The
acknowledgement goes missing in the two ways that leave no provider error behind:
the vault cannot save it, or the process waiting for it is killed.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from functools import partial
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from sqlmodel import Session

from app.core.config import settings
from app.core.time import utcnow
from app.db.models import (
    PrinterDispatchLease,
    PrinterStatus,
    PrintJob,
    PrintJobState,
)
from app.modules.printing.printer_jobs import (
    dispatch_next,
    reconcile_stranded_dispatches,
)
from app.modules.printing.printer_provider import (
    build_provider_registry,
    get_provider_client,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import a_gcode_artifact, build_printer
from tests.fakes.mock_printer import MockState, create_app
from tests.fakes.server import start_server
from tests.paths import BACKEND_DIR

UPLOAD = "/server/files/upload"
START = "/printer/print/start"
OUTCOME_UNKNOWN = "dispatch_outcome_unknown"


@dataclass
class QueuedPrint:
    job_id: int
    printer_id: int
    printer: MockState
    commands: list[str] = field(default_factory=list)
    hold_reply_to: str | None = None
    held: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)


@pytest.fixture
def queued_print(e2e_db: Session, superuser_headers) -> Iterator[QueuedPrint]:
    """One queued job, for an emulator that can act on a command and not answer."""
    app, state = create_app(print_seconds=600)
    queued = QueuedPrint(job_id=0, printer_id=0, printer=state)

    @app.middleware("http")
    async def observe(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path in (UPLOAD, START):
            queued.commands.append(path)
        if path == queued.hold_reply_to:
            queued.held.set()
            await asyncio.to_thread(queued.release.wait, 30)
        return response

    server = start_server(app)
    try:
        printer = build_printer(
            e2e_db, moonraker_url=server.base_url, status=PrinterStatus.READY
        )
        assert printer.id is not None
        queued.printer_id = printer.id
        yield queued
    finally:
        queued.release.set()
        server.stop()


async def _enqueue(
    api: httpx.AsyncClient, headers: dict[str, str], session: Session, printer_id: int
) -> int:
    artifact = a_gcode_artifact(session, "Recovery plate")
    get_backend().write_bytes(b"G28\n", artifact.path)
    response = await api.post(
        "/api/v1/fleet/queue",
        headers=headers,
        json={
            "file_id": artifact.id,
            "strategy": "manual",
            "printer_id": printer_id,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _dispatch() -> int | None:
    return await dispatch_next(
        partial(get_provider_client, registry=build_provider_registry())
    )


async def _kill_while_held(queued: QueuedPrint, session: Session, log: Path) -> None:
    """Run the next dispatch in a child and kill it before the reply arrives."""
    environment = {
        **os.environ,
        "PYTHONPATH": str(BACKEND_DIR),
        "VAULT_DB_URL": session.get_bind().engine.url.render_as_string(False),
        "VAULT_SECRETS_KEY": settings.secrets_key,
        "VAULT_STORAGE_IDENTITY": settings.storage_identity,
        "VAULT_DATA_DIR": str(settings.data_dir),
        "VAULT_THUMB_DIR": str(settings.thumb_dir),
        "VAULT_STAGING_DIR": str(settings.staging_dir),
    }
    with log.open("w") as output:
        process = subprocess.Popen(
            [sys.executable, "-m", "tests.fakes.fleet_dispatch_process"],
            env=environment,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    try:
        deadline = time.monotonic() + 60
        while not queued.held.is_set():
            assert process.poll() is None, log.read_text()[-4000:]
            assert time.monotonic() < deadline, log.read_text()[-4000:]
            await asyncio.sleep(0.05)
    finally:
        process.send_signal(signal.SIGKILL)
        process.wait(timeout=30)
        queued.release.set()


async def _assert_never_repeated(
    api: httpx.AsyncClient,
    headers: dict[str, str],
    session: Session,
    queued: QueuedPrint,
    commands: list[str],
) -> None:
    """Neither an operator retry nor another pass may send the job again."""
    retry = await api.post(
        f"/api/v1/fleet/queue/{queued.job_id}/retry", headers=headers
    )
    redispatched = await _dispatch()

    assert queued.commands == commands
    assert redispatched is None
    assert retry.status_code == 400, retry.text
    assert retry.json()["detail"] == "queue_job_not_retryable"
    session.expire_all()
    job = session.get_one(PrintJob, queued.job_id)
    assert job.state is PrintJobState.FAILED
    assert job.error == OUTCOME_UNKNOWN
    assert not job.retryable
    assert job.start_confirmed_at is None
    lease = session.get_one(PrinterDispatchLease, queued.printer_id)
    assert lease.job_id == queued.job_id


class TestFleetDispatchRecovery:
    @pytest.mark.asyncio
    async def test_unsaved_confirmation_cannot_start_a_second_print(
        self, api, superuser_headers, e2e_db, queued_print
    ) -> None:
        """The printer accepted the start, then the vault refused to record it."""
        queued_print.job_id = await _enqueue(
            api, superuser_headers, e2e_db, queued_print.printer_id
        )
        e2e_db.execute(
            text("""
                CREATE TRIGGER refuse_confirmation
                BEFORE UPDATE OF start_confirmed_at ON print_jobs
                WHEN NEW.start_confirmed_at IS NOT NULL
                BEGIN SELECT RAISE(ABORT, 'fixture cannot save confirmation'); END
            """)
        )
        e2e_db.commit()

        assert await _dispatch() == queued_print.job_id

        assert queued_print.printer.sim.is_active()
        await _assert_never_repeated(
            api, superuser_headers, e2e_db, queued_print, [UPLOAD, START]
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("boundary", "commands"),
        [
            pytest.param(UPLOAD, [UPLOAD], id="upload"),
            pytest.param(START, [UPLOAD, START], id="start"),
        ],
    )
    async def test_killed_dispatcher_cannot_start_a_second_print(
        self, api, superuser_headers, e2e_db, queued_print, tmp_path, boundary, commands
    ) -> None:
        queued_print.job_id = await _enqueue(
            api, superuser_headers, e2e_db, queued_print.printer_id
        )
        queued_print.hold_reply_to = boundary

        await _kill_while_held(queued_print, e2e_db, tmp_path / "dispatcher.log")

        assert queued_print.commands == commands
        assert queued_print.printer.sim.is_active() == (boundary == START)
        e2e_db.expire_all()
        stranded = e2e_db.get_one(PrintJob, queued_print.job_id)
        assert stranded.state is PrintJobState.UPLOADING
        assert (stranded.start_requested_at is not None) == (boundary == START)
        lease = e2e_db.get_one(PrinterDispatchLease, queued_print.printer_id)
        assert lease.job_id == queued_print.job_id

        assert reconcile_stranded_dispatches() == 0
        assert await _dispatch() is None
        lease.acquired_at = utcnow() - timedelta(minutes=31)
        e2e_db.commit()

        assert reconcile_stranded_dispatches() == 1

        await _assert_never_repeated(
            api, superuser_headers, e2e_db, queued_print, commands
        )
