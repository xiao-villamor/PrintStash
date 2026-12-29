"""An Elegoo start whose reply is lost is never sent to the printer again.

A Centauri starts printing before its reply arrives, so a dropped connection or a
timeout says nothing about whether the plate is already in use. When that failure
looked like an ordinary transport error, an operator's Retry sent a second start:
onto a running print, or onto the finished part once the printer became available.
If this module goes red, a queue retry can crash a print head into a part.

The queue, dispatcher, provider and pycentauri clients are the shipped ones. The
Carbon speaks SDCP over a loopback WebSocket, uploads use loopback HTTP, and the
Carbon 2 runs pycentauri's own request code over a simulated MQTT publisher.
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import timedelta

import httpx
import printstash_core.printers.elegoo_centauri as elegoo_client
import pycentauri.cc2 as cc2_transport
import pycentauri.client as carbon_transport
import pycentauri.upload as upload_transport
import pytest
from fastapi import FastAPI
from sqlmodel import Session, select

from app.db.models import (
    Printer,
    PrinterDispatchLease,
    PrinterProvider,
    PrinterStatus,
    PrintJob,
    PrintJobState,
)
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import (
    build_provider_registry,
    get_provider_client,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import a_gcode_artifact, build_printer
from tests.fakes.mock_centauri import (
    CC1_LEVELLING,
    FirstPush,
    SimulatedCC2Broker,
    StartFault,
    start_cc1_server,
)
from tests.fakes.print_sim import PrintSim
from tests.fakes.server import start_server

CARBON = "elegoo_centauri_carbon"
CARBON_2 = "elegoo_centauri_carbon_2"
PRINT_SECONDS = 600.0
REPLY_TIMEOUT_S = 0.5

LOST_REPLIES = [
    pytest.param(CARBON, StartFault.CLOSE, id="carbon-closed"),
    pytest.param(CARBON, StartFault.SILENCE, id="carbon-timeout"),
    pytest.param(CARBON_2, StartFault.SILENCE, id="carbon-2-timeout"),
]


@dataclass
class Centauri:
    """One queued job on one simulated printer."""

    api: httpx.AsyncClient
    headers: dict[str, str]
    db: Session
    printer_id: int
    job_id: int
    sim: PrintSim
    clock: list[float]
    starts: list[str]
    after_upload: list[Callable[[], None]] = field(default_factory=list)
    after_answer: list[Callable[[], None]] = field(default_factory=list)
    print_info: dict[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        registry = build_provider_registry()
        self._provider = lambda row: get_provider_client(row, registry=registry)

    async def dispatch(self) -> int | None:
        return await dispatch_next(self._provider)

    async def retry(self):
        return await self.api.post(
            f"/api/v1/fleet/queue/{self.job_id}/retry", headers=self.headers
        )

    def finish_print(self) -> None:
        self.clock[0] += PRINT_SECONDS + 1
        self.sim.progress()
        assert self.sim.state == "complete"

    async def observe(self, status: PrinterStatus) -> None:
        """Run the shipped hub worker until it stores the reported status."""
        await self.watch(lambda: self._status() == status)

    async def watch(self, done: Callable[[], bool]) -> None:
        """Run the shipped hub worker until it has stored what ``done`` reads."""
        stop = asyncio.Event()
        hub = PrinterHub(provider_builder=self._provider)
        worker = asyncio.create_task(hub._run_printer(self.printer_id, stop))
        try:
            async with asyncio.timeout(10):
                while not done():
                    await asyncio.sleep(0.02)
        finally:
            stop.set()
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    def _status(self) -> PrinterStatus:
        self.db.expire_all()
        return self.db.get_one(Printer, self.printer_id).status

    def job(self) -> PrintJob:
        self.db.expire_all()
        return self.db.get_one(PrintJob, self.job_id)

    def holds_printer(self) -> bool:
        self.db.expire_all()
        lease = self.db.get(PrinterDispatchLease, self.printer_id)
        return lease is not None and lease.job_id == self.job_id


@pytest.fixture
def centauri(
    api, superuser_headers, e2e_db, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable]:
    """Queue one job; each fault applies to one start command, in order."""
    monkeypatch.setitem(
        carbon_transport.Printer._request.__kwdefaults__, "timeout", REPLY_TIMEOUT_S
    )
    monkeypatch.setattr(cc2_transport, "CONTROL_TIMEOUT_S", REPLY_TIMEOUT_S)
    after_upload: list[Callable[[], None]] = []
    after_answer: list[Callable[[], None]] = []
    print_info: dict[str, object] = {}
    storage = FastAPI()

    @storage.api_route("/{path:path}", methods=["POST", "PUT"])
    async def receive(path: str) -> dict[str, str]:
        while after_upload:
            after_upload.pop()()
        return {"code": "000000"}

    with ExitStack() as stack:
        uploads = start_server(storage)
        stack.callback(uploads.stop)
        monkeypatch.setattr(upload_transport, "UPLOAD_PORT", uploads.port)

        async def begin(
            variant: str,
            *faults: StartFault,
            first_push: FirstPush = FirstPush.AT_ONCE,
        ) -> Centauri:
            clock = [0.0]
            sim = PrintSim(
                total_mm=1000.0,
                total_seconds=PRINT_SECONDS,
                print_seconds=PRINT_SECONDS,
                monotonic=lambda: clock[0],
            )
            carbon = start_cc1_server(
                sim,
                start_faults=faults,
                after_answer=after_answer,
                first_push=first_push,
                print_info=print_info,
            )
            stack.callback(carbon.stop)
            monkeypatch.setattr(carbon_transport, "WS_PORT", carbon.port)
            broker = SimulatedCC2Broker(sim, start_faults=faults)
            broker.install(monkeypatch)

            printer = build_printer(
                e2e_db,
                name="Centauri",
                provider=PrinterProvider.ELEGOO_CENTAURI,
                provider_variant=variant,
                elegoo_centauri_host="127.0.0.1",
                elegoo_centauri_access_code="mock",
                status=PrinterStatus.READY,
            )
            artifact = a_gcode_artifact(e2e_db, "Bracket")
            get_backend().write_bytes(b"G28\n", artifact.path)
            queued = await api.post(
                "/api/v1/fleet/queue",
                headers=superuser_headers,
                json={
                    "file_id": artifact.id,
                    "printer_id": printer.id,
                    "strategy": "manual",
                },
            )
            assert queued.status_code == 201, queued.text
            return Centauri(
                api=api,
                headers=superuser_headers,
                db=e2e_db,
                printer_id=printer.id,
                job_id=queued.json()["id"],
                sim=sim,
                clock=clock,
                starts={CARBON: carbon.starts, CARBON_2: broker.starts}[variant],
                after_upload=after_upload,
                after_answer=after_answer,
                print_info=print_info,
            )

        yield begin


@pytest.fixture
def closed_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


class TestQueuedStart:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("variant", [CARBON, CARBON_2])
    async def test_a_confirmed_start_is_recorded(self, centauri, variant) -> None:
        printer = await centauri(variant)

        assert await printer.dispatch() == printer.job_id

        job = printer.job()
        assert job.state == PrintJobState.STARTED
        assert job.start_confirmed_at is not None
        assert printer.starts == ["standby"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("variant", "fault"), LOST_REPLIES)
    async def test_a_lost_reply_holds_the_printer(
        self, centauri, variant, fault
    ) -> None:
        printer = await centauri(variant, fault)

        assert await printer.dispatch() == printer.job_id

        assert printer.sim.state == "printing"
        job = printer.job()
        assert job.state == PrintJobState.FAILED
        assert job.error == "dispatch_outcome_unknown"
        assert job.start_confirmed_at is None
        assert not job.retryable
        assert printer.holds_printer()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "first_push", [FirstPush.AFTER_A_FULL_PERIOD, FirstPush.NEVER]
    )
    async def test_an_idle_carbon_slow_to_push_its_status_starts(
        self, centauri, first_push
    ) -> None:
        printer = await centauri(CARBON, first_push=first_push)

        assert await printer.dispatch() == printer.job_id

        assert printer.starts == ["standby"]
        assert printer.job().state == PrintJobState.STARTED

    @pytest.mark.asyncio
    async def test_waits_for_a_printer_that_stops_answering_before_the_start(
        self, centauri, monkeypatch, closed_port
    ) -> None:
        printer = await centauri(CARBON)
        listening = carbon_transport.WS_PORT
        printer.after_upload.append(
            lambda: monkeypatch.setattr(carbon_transport, "WS_PORT", closed_port)
        )
        assert await printer.dispatch() is None
        assert printer.starts == []
        assert printer.job().state == PrintJobState.QUEUED
        assert not printer.holds_printer()

        monkeypatch.setattr(carbon_transport, "WS_PORT", listening)
        await printer.dispatch()

        assert printer.starts == ["standby"]
        assert printer.job().state == PrintJobState.STARTED

    @pytest.mark.asyncio
    async def test_a_levelled_start_keeps_its_job(self, centauri, e2e_db) -> None:
        """A Carbon levels the bed for about eight minutes before it names the file."""
        printer = await centauri(CARBON)
        await printer.dispatch()
        printer.print_info.update(CC1_LEVELLING)
        await printer.observe(PrinterStatus.PRINTING)
        assert printer.job().state == PrintJobState.STARTED

        job = printer.job()
        job.start_requested_at -= timedelta(minutes=8)
        e2e_db.commit()
        printer.print_info.clear()
        await printer.watch(lambda: printer.job().state != PrintJobState.STARTED)

        assert e2e_db.exec(select(PrintJob)).all() == [printer.job()]
        assert printer.job().state == PrintJobState.PRINTING

    @pytest.mark.asyncio
    async def test_an_unsatisfactory_carbon_ack_holds_the_printer(
        self, centauri
    ) -> None:
        printer = await centauri(CARBON, StartFault.REFUSE)

        assert await printer.dispatch() == printer.job_id

        job = printer.job()
        assert job.state == PrintJobState.FAILED
        assert job.error == "dispatch_outcome_unknown"
        assert job.start_confirmed_at is None
        assert printer.holds_printer()


@pytest.mark.parametrize("variant", [CARBON, CARBON_2])
class TestFileNotVisibleYet:
    @pytest.fixture(autouse=True)
    def short_waits(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(elegoo_client, "_FILE_VISIBLE_WAIT_S", 0.01)

    @pytest.mark.asyncio
    async def test_starts_once_when_the_file_shows_up(self, centauri, variant) -> None:
        printer = await centauri(variant, *[StartFault.FILE_NOT_FOUND] * 2)

        assert await printer.dispatch() == printer.job_id

        assert printer.starts == ["standby"] * 3
        assert printer.sim.state == "printing"
        assert printer.job().state == PrintJobState.STARTED

    @pytest.mark.asyncio
    async def test_frees_the_printer_when_the_file_never_shows_up(
        self, centauri, variant
    ) -> None:
        printer = await centauri(variant, *[StartFault.FILE_NOT_FOUND] * 6)
        await printer.dispatch()
        job = printer.job()
        assert (job.state, job.error, job.retryable) == (
            PrintJobState.FAILED,
            "printer_file_not_visible",
            True,
        )
        assert printer.sim.state == "standby"
        assert not printer.holds_printer()

        retry = await printer.retry()
        await printer.dispatch()

        assert retry.status_code == 200, retry.text
        assert printer.starts == ["standby"] * 7
        assert printer.job().state == PrintJobState.STARTED

    @pytest.mark.asyncio
    async def test_a_lost_reply_after_the_wait_holds_the_printer(
        self, centauri, variant
    ) -> None:
        printer = await centauri(variant, StartFault.FILE_NOT_FOUND, StartFault.SILENCE)

        await printer.dispatch()

        assert printer.starts == ["standby"] * 2
        assert printer.job().error == "dispatch_outcome_unknown"
        assert printer.holds_printer()


class TestRetry:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(("variant", "fault"), LOST_REPLIES)
    async def test_is_refused_while_the_lost_start_prints(
        self, centauri, variant, fault
    ) -> None:
        printer = await centauri(variant, fault)
        await printer.dispatch()
        assert printer.sim.state == "printing"

        retry = await printer.retry()
        await printer.dispatch()

        assert printer.starts == ["standby"]
        assert retry.status_code == 400, retry.text
        assert retry.json()["detail"] == "queue_job_not_retryable"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("variant", "fault"), LOST_REPLIES)
    async def test_is_refused_after_the_lost_start_finishes(
        self, centauri, variant, fault
    ) -> None:
        printer = await centauri(variant, fault)
        await printer.dispatch()
        printer.finish_print()

        retry = await printer.retry()
        await printer.dispatch()

        assert printer.starts == ["standby"]
        assert retry.status_code == 400, retry.text
        assert retry.json()["detail"] == "queue_job_not_retryable"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("variant", "fault"), LOST_REPLIES)
    async def test_leaves_nothing_to_dispatch_when_the_printer_is_available_again(
        self, centauri, variant, fault
    ) -> None:
        printer = await centauri(variant, fault)
        await printer.dispatch()
        await printer.observe(PrinterStatus.PRINTING)
        retry = await printer.retry()
        assert await printer.dispatch() is None

        printer.finish_print()
        await printer.observe(PrinterStatus.READY)
        dispatched = await printer.dispatch()

        assert printer.starts == ["standby"]
        assert dispatched is None
        assert retry.status_code == 400, retry.text

    @pytest.mark.asyncio
    async def test_starts_a_print_whose_connection_was_refused(
        self, centauri, monkeypatch, closed_port
    ) -> None:
        printer = await centauri(CARBON)
        listening = carbon_transport.WS_PORT
        printer.after_upload.append(
            lambda: printer.after_answer.append(
                lambda: monkeypatch.setattr(carbon_transport, "WS_PORT", closed_port)
            )
        )
        await printer.dispatch()
        assert printer.starts == []
        assert not printer.holds_printer()
        monkeypatch.setattr(carbon_transport, "WS_PORT", listening)

        retry = await printer.retry()
        await printer.dispatch()

        assert retry.status_code == 200, retry.text
        assert printer.starts == ["standby"]
        assert printer.job().state == PrintJobState.STARTED

    @pytest.mark.asyncio
    async def test_starts_a_print_the_carbon_2_refused(self, centauri) -> None:
        printer = await centauri(CARBON_2, StartFault.REFUSE)
        await printer.dispatch()
        assert printer.sim.state == "standby"
        assert not printer.holds_printer()

        retry = await printer.retry()
        await printer.dispatch()

        assert retry.status_code == 200, retry.text
        assert printer.starts == ["standby", "standby"]
        assert printer.job().state == PrintJobState.STARTED


class TestResolveDispatch:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(("variant", "fault"), LOST_REPLIES)
    async def test_releases_the_printer_without_another_start(
        self, centauri, variant, fault
    ) -> None:
        printer = await centauri(variant, fault)
        await printer.dispatch()
        printer.finish_print()

        resolved = await printer.api.post(
            f"/api/v1/fleet/queue/{printer.job_id}/resolve-dispatch",
            headers=printer.headers,
            json={"resolution": "printed"},
        )
        await printer.dispatch()

        assert resolved.status_code == 200, resolved.text
        assert printer.job().state == PrintJobState.COMPLETED
        assert not printer.holds_printer()
        assert printer.starts == ["standby"]
