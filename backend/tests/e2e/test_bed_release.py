"""A printer that asks for its bed to be released runs nothing before that.

A print can end without a live report of it: an operator says what an uncertain
start did, the printer's own history tells how a run ended, or the print vanishes
in a power cut. Something is on the bed all the same, so the next queued print
waits for the same release.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from functools import partial
from typing import Any

import httpx
import pytest
from printstash_core_testkit.printer_faults import StartReply
from sqlmodel import Session

from app.db.models import (
    OperatorGateState,
    Printer,
    PrinterStatus,
    PrintJob,
    PrintJobState,
)
from app.modules.printing import history_sync
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import (
    build_provider_registry,
    get_provider_client,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import a_gcode_artifact, build_printer
from tests.fakes.mock_printer import MockState, create_app
from tests.fakes.server import start_server

QUEUE = "/api/v1/fleet/queue"


async def _dispatch() -> int | None:
    return await dispatch_next(
        partial(get_provider_client, registry=build_provider_registry())
    )


@dataclass
class Bench:
    api: httpx.AsyncClient
    headers: dict[str, str]
    session: Session
    printer_id: int
    device: MockState

    async def enqueue(self, name: str) -> int:
        artifact = a_gcode_artifact(self.session, name)
        get_backend().write_bytes(b"G28\n", artifact.path)
        queued = await self.post(
            "",
            {
                "file_id": artifact.id,
                "strategy": "manual",
                "printer_id": self.printer_id,
            },
        )
        return queued["id"]

    async def post(self, action: str, body: dict[str, object]) -> dict[str, Any]:
        path = "/".join(filter(None, (QUEUE, action)))
        response = await self.api.post(path, headers=self.headers, json=body)
        assert response.is_success, response.text
        return response.json()

    def job(self, job_id: int) -> PrintJob:
        return self.session.get_one(PrintJob, job_id, populate_existing=True)

    async def report(self) -> None:
        """Hand a hub what the emulator reports now."""
        self.session.expire_all()
        printer = self.session.get_one(Printer, self.printer_id)
        client = get_provider_client(printer, registry=build_provider_registry())
        report = await client.query_status()
        await PrinterHub()._handle_status(self.printer_id, report["result"]["status"])

    async def lose_print(self) -> None:
        """Drop the running print as a power cut does, and report the idle printer."""
        await self.report()
        self.device.sim.emergency_stop()
        await self.report()

    def finish_print(self) -> None:
        self.device.sim.speed = float("inf")
        self.device.status()
        assert self.device.history

    async def assert_waits_for_release(self, finished: int, following: int) -> None:
        assert self.job(finished).operator_gate_state is OperatorGateState.PENDING
        assert await _dispatch() is None
        assert self.job(following).state is PrintJobState.QUEUED

        await self.post(f"{finished}/operator-decision", {"action": "release"})

        assert await _dispatch() == following


@pytest.fixture
def bench(api, superuser_headers, e2e_db) -> Iterator[Bench]:
    emulator, device = create_app(print_seconds=600)
    server = start_server(emulator)
    try:
        printer = build_printer(
            e2e_db,
            moonraker_url=server.base_url,
            status=PrinterStatus.READY,
            operator_release_required=True,
        )
        assert printer.id is not None
        yield Bench(api, superuser_headers, e2e_db, printer.id, device)
    finally:
        server.stop()


@pytest.mark.asyncio
class TestBedRelease:
    async def test_waits_after_an_operator_says_an_uncertain_start_printed(self, bench):
        bench.device.start_replies = [StartReply.LOST_AFTER_START]
        first = await bench.enqueue("First plate")
        following = await bench.enqueue("Next plate")
        assert await _dispatch() == first
        bench.finish_print()

        await bench.post(f"{first}/resolve-dispatch", {"resolution": "printed"})

        await bench.assert_waits_for_release(first, following)

    async def test_waits_after_the_printer_history_ends_a_print(
        self, bench, work_engine
    ):
        first = await bench.enqueue("First plate")
        following = await bench.enqueue("Next plate")
        assert await _dispatch() == first
        bench.finish_print()

        history_sync.request_for(bench.printer_id)
        work_engine.drain()

        assert bench.job(first).state is PrintJobState.COMPLETED
        await bench.assert_waits_for_release(first, following)

    async def test_waits_after_a_running_print_vanishes(self, bench):
        first = await bench.enqueue("First plate")
        following = await bench.enqueue("Next plate")
        assert await _dispatch() == first

        await bench.lose_print()

        assert bench.job(first).error == "provider_job_disappeared"
        await bench.assert_waits_for_release(first, following)

    async def test_asks_for_one_release_when_history_ends_a_vanished_print(
        self, bench, work_engine
    ):
        first = await bench.enqueue("First plate")
        assert await _dispatch() == first
        await bench.lose_print()
        await bench.post(f"{first}/operator-decision", {"action": "release"})

        bench.device.start(bench.job(first).remote_filename)
        bench.finish_print()
        history_sync.request_for(bench.printer_id)
        work_engine.drain()

        assert bench.job(first).state is PrintJobState.COMPLETED
        assert bench.job(first).operator_gate_state is OperatorGateState.RELEASED

    async def test_a_retried_print_asks_for_a_new_release(self, bench, work_engine):
        first = await bench.enqueue("First plate")
        assert await _dispatch() == first
        await bench.lose_print()
        bench.device.start(bench.job(first).remote_filename)
        bench.finish_print()
        bench.device.history[0]["status"] = "klippy_shutdown"
        history_sync.request_for(bench.printer_id)
        work_engine.drain()

        await bench.post(f"{first}/retry", {})

        assert bench.job(first).operator_gate_state is OperatorGateState.NOT_REQUIRED
        assert await _dispatch() == first
        await bench.report()
        bench.finish_print()
        await bench.report()
        assert bench.job(first).operator_gate_state is OperatorGateState.PENDING

    async def test_an_uncertain_start_that_did_not_print_leaves_the_bed_clear(
        self, bench
    ):
        bench.device.start_replies = [StartReply.LOST_BEFORE_START]
        first = await bench.enqueue("First plate")
        following = await bench.enqueue("Next plate")
        assert await _dispatch() == first

        await bench.post(f"{first}/resolve-dispatch", {"resolution": "did_not_print"})

        assert bench.job(first).operator_gate_state is OperatorGateState.NOT_REQUIRED
        assert await _dispatch() == following
