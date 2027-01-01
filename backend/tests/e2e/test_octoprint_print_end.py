"""One OctoPrint print ends once, however its next one starts.

OctoPrint announces ``PrintDone`` while it still counts as printing: the printer has to
carry out its last moves first. Those seconds belong to the print that ended. A real hub
follows the push socket here, because only its frames carry that order.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

import httpx
import pytest
import pytest_asyncio
from printstash_core_testkit.mock_octoprint import PUSH_INTERVAL_S
from sqlmodel import Session, col, select

from app.db.models import File, PrinterProvider, PrintJob, PrintJobState
from app.modules.printing import repeats
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import (
    build_provider_registry,
    get_provider_client,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import a_gcode_artifact, build_printer
from tests.fakes.mock_octoprint import create_app
from tests.fakes.printer_hub import build_hub
from tests.fakes.server import start_server

QUEUE = "/api/v1/fleet/queue"
FINISHING_SECONDS = 1.5


@dataclass
class Bench:
    api: httpx.AsyncClient
    headers: dict[str, str]
    session: Session
    printer_id: int
    artifact: File
    octoprint: str

    async def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        response = await self.api.post(path, headers=self.headers, json=body)
        assert response.is_success, response.text
        return response.json()

    def jobs(self) -> list[PrintJob]:
        self.session.expire_all()
        return list(
            self.session.exec(
                select(PrintJob)
                .where(PrintJob.printer_id == self.printer_id)
                .order_by(col(PrintJob.id))
            )
        )

    async def printed(self, body: dict[str, Any]) -> PrintJob:
        """Queue a print, send it when its time comes and follow it to its end."""
        queued = await self.post(QUEUE, body)
        dispatch = partial(get_provider_client, registry=build_provider_registry())
        async with asyncio.timeout(20):
            while await dispatch_next(dispatch) != queued["id"]:
                await asyncio.sleep(0.1)
        return await self.followed(queued["id"])

    async def followed(self, job_id: int) -> PrintJob:
        """Wait for the end of a print, and for the frames sent after it."""
        async with asyncio.timeout(20):
            while (
                self.session.get_one(PrintJob, job_id, populate_existing=True).state
                is not PrintJobState.COMPLETED
            ):
                self.session.rollback()
                await asyncio.sleep(0.1)
            self.session.rollback()
            await self._rested()
        return self.session.get_one(PrintJob, job_id, populate_existing=True)

    async def _rested(self) -> None:
        async with httpx.AsyncClient(base_url=self.octoprint) as octoprint:
            while (await octoprint.get("/api/job")).json()["state"] != "Operational":
                await asyncio.sleep(0.1)
        await asyncio.sleep(3 * PUSH_INTERVAL_S)

    async def completed_in_statistics(self) -> int:
        response = await self.api.get(
            f"/api/v1/models/stats/prints/printers/{self.printer_id}",
            headers=self.headers,
        )
        assert response.is_success, response.text
        return response.json()["totals"]["completed"]


@pytest_asyncio.fixture
async def bench(api, superuser_headers, e2e_db) -> AsyncGenerator[Bench]:
    emulator, _sim = create_app(
        print_seconds=1.0, total_seconds=60.0, finishing_seconds=FINISHING_SECONDS
    )
    server = start_server(emulator)
    artifact = a_gcode_artifact(e2e_db, "Bracket")
    get_backend().write_bytes(b"G28\n", artifact.path)
    printer = build_printer(
        e2e_db, provider=PrinterProvider.OCTOPRINT, octoprint_url=server.base_url
    )
    assert printer.id is not None
    hub = build_hub(provider_builder=build_provider_registry())
    await hub.add_printer(printer.id)
    try:
        yield Bench(
            api, superuser_headers, e2e_db, printer.id, artifact, server.base_url
        )
    finally:
        await hub.stop_all()
        server.stop()


async def _start_from_files(bench: Bench, first: PrintJob) -> PrintJob:
    started = await bench.post(
        f"/api/v1/printers/{bench.printer_id}/start",
        {"remote_filename": first.remote_filename, "file_id": first.file_id},
    )
    return await bench.followed(started["id"])


async def _queue_again(bench: Bench, first: PrintJob) -> PrintJob:
    assert repeats.can_repeat(first)
    request = repeats.request(bench.session, first)
    return await bench.printed(request.model_dump(mode="json", exclude_unset=True))


@pytest.mark.asyncio
class TestPrintEnd:
    @pytest.mark.parametrize(
        ("wait", "again"),
        [
            pytest.param(None, _start_from_files, id="queue-then-files"),
            pytest.param(timedelta(seconds=2), _queue_again, id="schedule-then-repeat"),
        ],
    )
    async def test_two_prints_of_one_file_are_two_completions(
        self,
        bench: Bench,
        wait: timedelta | None,
        again: Callable[[Bench, PrintJob], Awaitable[PrintJob]],
    ) -> None:
        body: dict[str, Any] = {
            "file_id": bench.artifact.id,
            "strategy": "manual",
            "printer_id": bench.printer_id,
        }
        if wait is not None:
            body["start"] = {
                "mode": "at_time",
                "at": (datetime.now(UTC) + wait).isoformat(),
            }

        first = await bench.printed(body)
        after_first = [(job.id, job.source, job.state) for job in bench.jobs()]
        second = await again(bench, first)

        assert after_first == [(first.id, "vault", PrintJobState.COMPLETED)]
        assert [(job.id, job.source, job.state) for job in bench.jobs()] == [
            (first.id, "vault", PrintJobState.COMPLETED),
            (second.id, "vault", PrintJobState.COMPLETED),
        ]
        assert await bench.completed_in_statistics() == 2
