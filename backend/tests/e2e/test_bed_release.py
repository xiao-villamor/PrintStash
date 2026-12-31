"""A printer that asks for its bed to be released runs nothing before that.

A print can end without a live report of it: an operator says what an uncertain
start did, the printer's own history tells how a run ended, or the print vanishes
in a power cut. A print can even start and end at the printer while PrintStash is
away. Something is on the bed all the same, so the next queued print waits for the
same release.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import Any

import httpx
import pytest
from printstash_core_testkit.printer_faults import StartReply
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import (
    OperatorGateState,
    Printer,
    PrinterStatus,
    PrintJob,
    PrintJobState,
)
from app.db.models.types import PROVIDER_JOB_DISAPPEARED
from app.db.session import get_session_factory
from app.modules.printing import history_sync
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import (
    build_provider_registry,
    get_provider_client,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import (
    a_gcode_artifact,
    build_history_sync,
    build_print_job,
    build_printer,
)
from tests.fakes.mock_printer import MockState, create_app
from tests.fakes.printer_hub import build_hub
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
        await build_hub()._handle_status(self.printer_id, report["result"]["status"])

    @asynccontextmanager
    async def reconnected(self) -> AsyncGenerator[None]:
        """Follow the printer again, up to the request to read its history."""
        hub = build_hub(provider_builder=build_provider_registry())
        await hub.add_printer(self.printer_id)
        try:
            async with asyncio.timeout(10):
                while self.printer_id not in hub._history_requested:
                    await asyncio.sleep(0.01)
            yield
        finally:
            await hub.stop_all()

    async def lose_print(self) -> None:
        """Drop the running print as a power cut does, and report the idle printer."""
        await self.report()
        self.device.sim.emergency_stop()
        await self.report()

    def finish_print(self) -> None:
        self.device.sim.speed = float("inf")
        self.device.status()
        assert self.device.history

    def vanished_print(self, name: str, *, days_ago: int) -> int:
        """Record a print that vanished long ago, and its end in the history."""
        printer = self.session.get_one(Printer, self.printer_id)
        started = utcnow() - timedelta(days=days_ago)
        ended = started + timedelta(hours=1)
        added = (started - timedelta(days=1)).replace(tzinfo=None)
        printer.created_at = min(printer.created_at, added)
        job = build_print_job(
            self.session,
            a_gcode_artifact(self.session, name),
            printer=printer,
            state=PrintJobState.FAILED,
            source="vault",
            error=PROVIDER_JOB_DISAPPEARED,
            started_at=started,
            finished_at=ended,
        )
        self.device.history.append(
            {
                "job_id": f"{days_ago:06X}",
                "exists": True,
                "filename": job.remote_filename,
                "status": "klippy_shutdown",
                "start_time": started.timestamp(),
                "end_time": ended.timestamp(),
                "print_duration": 3600.0,
                "total_duration": 3600.0,
                "filament_used": 1000.0,
                "metadata": {},
                "auxiliary_data": [],
            }
        )
        return job.id

    async def beds_waiting(self) -> list[dict[str, Any]]:
        """The prints whose bed the queue asks a person to clear."""
        response = await self.api.get(QUEUE, headers=self.headers)
        assert response.is_success, response.text
        return [
            row for row in response.json() if row["operator_gate_state"] == "pending"
        ]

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
        build_history_sync(e2e_db, printer)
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

        history_sync.request_for(get_session_factory(), bench.printer_id)
        work_engine.drain()

        assert bench.job(first).state is PrintJobState.COMPLETED
        await bench.assert_waits_for_release(first, following)

    async def test_waits_after_a_print_started_at_the_printer(self, bench):
        """Its file is unknown here, so the release cannot lean on a Model."""
        following = await bench.enqueue("Next plate")
        bench.device.start("made-at-the-printer.gcode")
        await bench.report()
        bench.finish_print()
        await bench.report()

        waiting = await bench.beds_waiting()

        assert [row["remote_filename"] for row in waiting] == [
            "made-at-the-printer.gcode"
        ]
        await bench.assert_waits_for_release(waiting[0]["id"], following)

    @pytest.mark.parametrize("watched", [True, False], ids=["watched", "history"])
    async def test_one_release_clears_a_bed_two_prints_used(
        self, bench, work_engine, watched
    ):
        """Whoever starts the second print has already taken the first part away."""
        first = await bench.enqueue("First plate")
        following = await bench.enqueue("Next plate")
        assert await _dispatch() == first
        await bench.report()
        bench.finish_print()
        await bench.report()
        assert [row["id"] for row in await bench.beds_waiting()] == [first]

        bench.device.sim.speed = 1.0
        bench.device.start("made-at-the-printer.gcode")
        if watched:
            await bench.report()
            bench.finish_print()
            await bench.report()
        else:
            bench.finish_print()
            history_sync.request_for(get_session_factory(), bench.printer_id)
            work_engine.drain()

        [waiting] = await bench.beds_waiting()
        assert waiting["remote_filename"] == "made-at-the-printer.gcode"
        await bench.assert_waits_for_release(waiting["id"], following)

    async def test_waits_after_a_print_made_while_printstash_was_away(
        self, bench, work_engine
    ):
        following = await bench.enqueue("Next plate")
        bench.device.start("made-at-the-printer.gcode")
        bench.finish_print()

        async with bench.reconnected():
            printer = bench.session.get_one(
                Printer, bench.printer_id, populate_existing=True
            )
            assert printer.status is PrinterStatus.READY
            assert await _dispatch() is None
            assert await bench.beds_waiting() == []

            work_engine.drain()

            waiting = await bench.beds_waiting()
            assert [row["remote_filename"] for row in waiting] == [
                "made-at-the-printer.gcode"
            ]
            await bench.assert_waits_for_release(waiting[0]["id"], following)

    async def test_starts_after_reconnecting_to_a_printer_that_made_nothing(
        self, bench, work_engine
    ):
        following = await bench.enqueue("Next plate")

        async with bench.reconnected():
            assert await _dispatch() is None

            work_engine.drain()

            assert bench.job(following).state is not PrintJobState.QUEUED
            assert await bench.beds_waiting() == []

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
        history_sync.request_for(get_session_factory(), bench.printer_id)
        work_engine.drain()

        assert bench.job(first).state is PrintJobState.COMPLETED
        assert bench.job(first).operator_gate_state is OperatorGateState.RELEASED

    async def test_waits_after_a_print_is_cancelled_in_printstash(self, bench):
        first = await bench.enqueue("First plate")
        following = await bench.enqueue("Next plate")
        assert await _dispatch() == first
        await bench.report()

        response = await bench.api.post(
            f"/api/v1/printers/{bench.printer_id}/cancel", headers=bench.headers
        )

        assert response.is_success, response.text
        assert bench.job(first).state is PrintJobState.CANCELLED
        await bench.report()
        await bench.assert_waits_for_release(first, following)

    @pytest.mark.parametrize(
        ("end", "state"),
        [("cancel", PrintJobState.CANCELLED), ("fail", PrintJobState.FAILED)],
    )
    async def test_asks_for_the_release_of_a_print_that_ends_early(
        self, bench, end, state
    ):
        first = await bench.enqueue("First plate")
        assert await _dispatch() == first
        await bench.report()

        getattr(bench.device.sim, end)()
        await bench.report()

        assert bench.job(first).state is state
        assert bench.job(first).operator_gate_state is OperatorGateState.PENDING

    async def test_waits_after_the_printer_history_says_a_print_failed(
        self, bench, work_engine
    ):
        first = await bench.enqueue("First plate")
        following = await bench.enqueue("Next plate")
        assert await _dispatch() == first
        bench.finish_print()
        bench.device.history[0]["status"] = "klippy_shutdown"

        history_sync.request_for(get_session_factory(), bench.printer_id)
        work_engine.drain()

        assert bench.job(first).state is PrintJobState.FAILED
        await bench.assert_waits_for_release(first, following)

    async def test_asks_only_for_the_last_of_the_old_prints_history_ends(
        self, bench, work_engine
    ):
        old = [bench.vanished_print(f"Old {days}", days_ago=days) for days in (90, 60)]
        last = bench.vanished_print("Last plate", days_ago=30)

        history_sync.request_for(get_session_factory(), bench.printer_id)
        work_engine.drain()
        following = await bench.enqueue("Next plate")

        assert [bench.job(job).error for job in (*old, last)] == [None] * 3
        assert [bench.job(job).operator_gate_state for job in old] == [
            OperatorGateState.NOT_REQUIRED
        ] * 2
        await bench.assert_waits_for_release(last, following)

    async def test_an_old_print_history_ends_does_not_stop_a_queue_that_moved_on(
        self, bench, work_engine
    ):
        old = bench.vanished_print("Old plate", days_ago=90)
        started = utcnow() - timedelta(days=1)
        build_print_job(
            bench.session,
            a_gcode_artifact(bench.session, "Yesterday"),
            printer=bench.session.get_one(Printer, bench.printer_id),
            state=PrintJobState.COMPLETED,
            source="vault",
            started_at=started,
            finished_at=started + timedelta(hours=1),
            operator_gate_state=OperatorGateState.RELEASED,
        )

        history_sync.request_for(get_session_factory(), bench.printer_id)
        work_engine.drain()
        following = await bench.enqueue("Next plate")

        assert bench.job(old).error is None
        assert await _dispatch() == following

    async def test_a_later_print_on_another_printer_does_not_clear_the_bed(
        self, bench, work_engine
    ):
        vanished = bench.vanished_print("Old plate", days_ago=90)
        started = utcnow() - timedelta(days=1)
        build_print_job(
            bench.session,
            a_gcode_artifact(bench.session, "Elsewhere"),
            printer=build_printer(bench.session, name="Other printer"),
            state=PrintJobState.COMPLETED,
            source="vault",
            started_at=started,
            finished_at=started + timedelta(hours=1),
            operator_gate_state=OperatorGateState.RELEASED,
        )

        history_sync.request_for(get_session_factory(), bench.printer_id)
        work_engine.drain()
        following = await bench.enqueue("Next plate")

        await bench.assert_waits_for_release(vanished, following)

    async def test_a_later_print_started_at_the_printer_does_not_clear_the_bed(
        self, bench, work_engine
    ):
        vanished = bench.vanished_print("Old plate", days_ago=90)
        started = utcnow() - timedelta(days=1)
        build_print_job(
            bench.session,
            a_gcode_artifact(bench.session, "At the printer"),
            printer=bench.session.get_one(Printer, bench.printer_id),
            state=PrintJobState.COMPLETED,
            source="external",
            started_at=started,
            finished_at=started + timedelta(hours=1),
            operator_gate_state=OperatorGateState.RELEASED,
        )

        history_sync.request_for(get_session_factory(), bench.printer_id)
        work_engine.drain()
        following = await bench.enqueue("Next plate")

        await bench.assert_waits_for_release(vanished, following)

    async def test_a_later_job_that_never_printed_does_not_clear_the_bed(
        self, bench, work_engine
    ):
        vanished = bench.vanished_print("Old plate", days_ago=90)
        started = utcnow() - timedelta(days=1)
        build_print_job(
            bench.session,
            a_gcode_artifact(bench.session, "Never sent"),
            printer=bench.session.get_one(Printer, bench.printer_id),
            state=PrintJobState.FAILED,
            source="vault",
            error="operator_confirmed_not_printed",
            started_at=started,
            finished_at=started,
        )

        history_sync.request_for(get_session_factory(), bench.printer_id)
        work_engine.drain()
        following = await bench.enqueue("Next plate")

        await bench.assert_waits_for_release(vanished, following)

    async def test_an_old_print_asks_nothing_while_another_one_runs(
        self, bench, work_engine
    ):
        running = await bench.enqueue("Running now")
        assert await _dispatch() == running
        await bench.report()
        assert bench.job(running).state is PrintJobState.PRINTING
        old = bench.vanished_print("Old plate", days_ago=90)

        history_sync.request_for(get_session_factory(), bench.printer_id)
        work_engine.drain()

        assert bench.job(old).error is None
        assert bench.job(old).operator_gate_state is OperatorGateState.NOT_REQUIRED

    async def test_waits_for_the_last_print_after_the_clock_was_set_back(
        self, bench, work_engine
    ):
        ahead = utcnow() + timedelta(minutes=30)
        build_print_job(
            bench.session,
            a_gcode_artifact(bench.session, "Before the power cut"),
            printer=bench.session.get_one(Printer, bench.printer_id),
            state=PrintJobState.COMPLETED,
            source="vault",
            started_at=ahead,
            finished_at=ahead + timedelta(minutes=10),
            operator_gate_state=OperatorGateState.RELEASED,
        )
        first = await bench.enqueue("On the bed")
        assert await _dispatch() == first
        bench.finish_print()

        history_sync.request_for(get_session_factory(), bench.printer_id)
        work_engine.drain()
        following = await bench.enqueue("Next plate")

        await bench.assert_waits_for_release(first, following)

    async def test_waits_after_an_operator_closes_a_stale_print(self, bench):
        first = await bench.enqueue("First plate")
        following = await bench.enqueue("Next plate")
        assert await _dispatch() == first
        bench.device.sim.emergency_stop()

        await bench.post(f"{first}/resolve", {"resolution": "failed"})

        await bench.assert_waits_for_release(first, following)

    async def test_waits_for_a_print_an_operator_closed_too_early(self, bench):
        first = await bench.enqueue("First plate")
        following = await bench.enqueue("Next plate")
        assert await _dispatch() == first
        running = bench.job(first).remote_filename

        await bench.post(f"{first}/resolve", {"resolution": "failed"})
        await bench.post(f"{first}/operator-decision", {"action": "release"})

        assert await _dispatch() is None
        assert bench.job(following).state is PrintJobState.QUEUED
        assert bench.device.sim.state == "printing"
        assert bench.device.sim.filename == running

        bench.finish_print()

        assert await _dispatch() == following

    async def test_a_cancelled_print_asks_nothing_where_no_release_is_required(
        self, bench
    ):
        printer = bench.session.get_one(Printer, bench.printer_id)
        printer.operator_release_required = False
        bench.session.commit()
        first = await bench.enqueue("First plate")
        following = await bench.enqueue("Next plate")
        assert await _dispatch() == first
        await bench.report()

        bench.device.sim.cancel()
        await bench.report()

        assert bench.job(first).operator_gate_state is OperatorGateState.NOT_REQUIRED
        assert await _dispatch() == following

    async def test_a_print_is_not_retried_onto_an_unreleased_bed(
        self, bench, work_engine
    ):
        first = await bench.enqueue("First plate")
        assert await _dispatch() == first
        bench.finish_print()
        bench.device.history[0]["status"] = "klippy_shutdown"
        history_sync.request_for(get_session_factory(), bench.printer_id)
        work_engine.drain()

        refused = await bench.api.post(f"{QUEUE}/{first}/retry", headers=bench.headers)

        assert refused.status_code == 409
        assert refused.json()["detail"] == "operator_release_required"
        assert bench.job(first).state is PrintJobState.FAILED
        assert await _dispatch() is None

        await bench.post(f"{first}/operator-decision", {"action": "release"})
        await bench.post(f"{first}/retry", {})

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
