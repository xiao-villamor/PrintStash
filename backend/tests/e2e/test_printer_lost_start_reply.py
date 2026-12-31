"""A start whose reply is lost never becomes a second print.

OctoPrint and PrusaLink answer a start with ``204``. When that reply is lost the
print may already be running, so every sender has to stop until an operator says
what happened. The emulators run on loopback and count the starts they receive.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum, auto

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import Response
from printstash_core_testkit.print_sim import PrintSim
from sqlmodel import Session, select

from app.db.models import (
    File,
    Printer,
    PrinterDispatchLease,
    PrinterProvider,
    PrintJob,
    PrintJobState,
    SpoolReservationAttempt,
    StockAttemptState,
    SystemConfig,
)
from app.main import app
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import (
    build_provider_registry,
    get_provider_client,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import (
    a_gcode_artifact,
    build_metadata,
    build_printer,
    build_system_config,
)
from tests.factories.stock_reservations import build_plain_demand
from tests.fakes import mock_octoprint, mock_printer, mock_prusalink
from tests.fakes.server import RunningServer, start_server

QUEUE = "/api/v1/fleet/queue"
UNKNOWN = "dispatch_outcome_unknown"
REMOTE = "existing.gcode"
REFUSED = {
    PrinterProvider.OCTOPRINT: "provider_no_active_job",
    PrinterProvider.PRUSALINK: "provider_transport_error",
}


class Fault(StrEnum):
    TRUNCATED_START = auto()
    START_SERVER_ERROR = auto()
    START_REFUSED = auto()
    UNREACHABLE_BEFORE_START = auto()
    TRUNCATED_UPLOAD = auto()


LOST_REPLIES = [Fault.TRUNCATED_START, Fault.START_SERVER_ERROR]


def _truncated() -> Response:
    return Response(b"{", headers={"Content-Length": "64"})


@dataclass
class Device:
    """One printer behind an emulator, and the starts that reached it."""

    printer: Printer
    artifact: File
    sim: PrintSim
    starts: list[int]
    faults: set[Fault]

    def finish_print(self) -> None:
        self.sim.speed = float("inf")
        assert self.sim.progress() == 1.0
        assert not self.sim.is_active()


@dataclass
class Wire:
    """Breaks one exchange after the emulator has acted on it."""

    starts: list[int] = field(default_factory=list)
    faults: set[Fault] = field(default_factory=set)
    server: RunningServer | None = None
    uploaded: bool = False

    def install(self, emulator: FastAPI, last_read_before_start: str) -> None:
        @emulator.middleware("http")
        async def inject(request: Request, call_next):
            path = request.url.path
            if request.method == "POST" and path.endswith(".gcode"):
                if Fault.START_REFUSED in self.faults:
                    self.starts.append(409)
                    return Response(status_code=409)
                reply = await call_next(request)
                self.starts.append(reply.status_code)
                if Fault.TRUNCATED_START in self.faults:
                    return _truncated()
                if Fault.START_SERVER_ERROR in self.faults:
                    return Response(status_code=500)
                return reply
            reply = await call_next(request)
            if path == "/api/files/local" or request.method == "PUT":
                self.uploaded = True
                if Fault.TRUNCATED_UPLOAD in self.faults:
                    return _truncated()
            if (
                Fault.UNREACHABLE_BEFORE_START in self.faults
                and self.uploaded
                and path == last_read_before_start
            ):
                self.stop_listening()
            return reply

    def stop_listening(self) -> None:
        """Refuse new connections while this reply still gets out."""
        assert self.server is not None
        for listener in self.server._server.servers:
            listener.close()


@pytest.fixture(params=[PrinterProvider.OCTOPRINT, PrinterProvider.PRUSALINK])
def device(request, e2e_db: Session) -> Iterator[Device]:
    wire = Wire()
    if request.param is PrinterProvider.OCTOPRINT:
        emulator, sim = mock_octoprint.create_app(print_seconds=600)
        wire.install(emulator, "/api/files/local")
    else:
        emulator, sim = mock_prusalink.create_app(print_seconds=600)
        wire.install(emulator, "/api/v1/storage")
    wire.server = start_server(emulator)
    try:
        url = wire.server.base_url
        printer = build_printer(
            e2e_db,
            provider=request.param,
            **(
                {"octoprint_url": url}
                if request.param is PrinterProvider.OCTOPRINT
                else {
                    "prusalink_url": url,
                    "prusalink_auth_mode": "api_key",
                    "prusalink_api_key": "fixture-key",
                }
            ),
        )
        artifact = a_gcode_artifact(e2e_db, "Lost reply plate")
        get_backend().write_bytes(b"; filament used [g] = 60\nG28\n", artifact.path)
        build_metadata(
            e2e_db,
            artifact,
            filament_weight_g=60,
            material_type="PLA",
            nozzle_diameter_mm=0.4,
        )
        build_plain_demand(e2e_db, artifact, 60)
        yield Device(printer, artifact, sim, wire.starts, wire.faults)
    finally:
        wire.server.stop()


@pytest.fixture
def spoolman(e2e_db: Session) -> Iterator[None]:
    emulator, _state = mock_printer.create_app(print_seconds=600)
    server = start_server(emulator)
    try:
        config = e2e_db.get(SystemConfig, 1) or build_system_config(e2e_db)
        config.spoolman_base_url = f"{server.base_url}/spoolman"
        config.spoolman_enabled = True
        e2e_db.add(config)
        e2e_db.commit()
        yield
    finally:
        server.stop()


async def _enqueue(api, headers, device: Device, **plan) -> int:
    response = await api.post(
        QUEUE,
        headers=headers,
        json={
            "file_id": device.artifact.id,
            "strategy": "manual",
            "printer_id": device.printer.id,
            **plan,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _stock_plan(api, headers) -> dict:
    spools = await api.get("/api/v1/spoolman/spools", headers=headers)
    assert spools.status_code == 200, spools.text
    return {
        "spool_id": 1,
        "spool_filament_id": 1,
        "spool_selection_target": spools.json()[0]["selection_target"],
    }


async def _enqueue_reserved(api, headers, device: Device) -> int:
    return await _enqueue(api, headers, device, **await _stock_plan(api, headers))


def _client_for(printer: Printer):
    return get_provider_client(printer, registry=build_provider_registry())


async def _dispatch() -> int | None:
    return await dispatch_next(_client_for)


async def _send_directly(api, headers, device: Device, route: str):
    return await api.post(
        f"/api/v1/printers/{device.printer.id}/{route}",
        headers=headers,
        json={"file_id": device.artifact.id, "start_print": True}
        if route == "send"
        else {"remote_filename": REMOTE},
    )


def _job(session: Session, job_id: int) -> PrintJob:
    return session.get_one(PrintJob, job_id, populate_existing=True)


def _lease(session: Session, device: Device) -> PrinterDispatchLease | None:
    session.expire_all()
    return session.get(PrinterDispatchLease, device.printer.id)


def _assert_held(session: Session, device: Device, job_id: int) -> None:
    job = _job(session, job_id)
    assert job.state == PrintJobState.FAILED
    assert job.error == UNKNOWN
    assert not job.retryable
    assert job.start_requested_at is not None
    assert job.start_confirmed_at is None
    lease = _lease(session, device)
    assert lease is not None and lease.job_id == job_id


@pytest.mark.asyncio
class TestLostStartReply:
    @pytest.mark.critical
    @pytest.mark.parametrize("fault", LOST_REPLIES)
    @pytest.mark.parametrize("finished", [False, True], ids=["printing", "finished"])
    async def test_refuses_to_retry_a_queued_start(
        self, api, superuser_headers, device, e2e_db, fault, finished
    ):
        job_id = await _enqueue(api, superuser_headers, device)
        device.faults.add(fault)

        assert await _dispatch() == job_id
        assert device.sim.is_active()
        if finished:
            device.finish_print()
        device.faults.clear()
        retry = await api.post(f"{QUEUE}/{job_id}/retry", headers=superuser_headers)
        redispatched = await _dispatch()

        assert device.starts == [204]
        assert redispatched is None
        assert retry.status_code == 400, retry.text
        assert retry.json()["detail"] == "queue_job_not_retryable"
        _assert_held(e2e_db, device, job_id)

    async def test_holds_other_queued_work_for_the_printer(
        self, api, superuser_headers, device, e2e_db
    ):
        job_id = await _enqueue(api, superuser_headers, device)
        waiting = await _enqueue(api, superuser_headers, device)
        device.faults.add(Fault.TRUNCATED_START)
        assert await _dispatch() == job_id
        device.faults.clear()
        device.finish_print()

        assert await _dispatch() is None

        assert device.starts == [204]
        assert _job(e2e_db, waiting).state == PrintJobState.QUEUED
        _assert_held(e2e_db, device, job_id)

    @pytest.mark.parametrize("fault", LOST_REPLIES)
    @pytest.mark.parametrize("route", ["send", "start"])
    async def test_refuses_to_repeat_a_direct_start(
        self, api, superuser_headers, device, e2e_db, fault, route
    ):
        device.faults.add(fault)

        lost = await _send_directly(api, superuser_headers, device, route)
        assert device.sim.is_active()
        device.finish_print()
        device.faults.clear()
        repeated = await _send_directly(api, superuser_headers, device, route)

        assert device.starts == [204]
        assert lost.status_code == 502, lost.text
        assert lost.json()["detail"] == UNKNOWN
        assert repeated.status_code == 409, repeated.text
        assert repeated.json()["detail"] == "printer_not_ready"
        lease = _lease(e2e_db, device)
        assert lease is not None
        _assert_held(e2e_db, device, lease.job_id)

    @pytest.mark.parametrize("fault", LOST_REPLIES)
    async def test_direct_start_keeps_the_spool_reserved_after_a_lost_reply(
        self, api, superuser_headers, spoolman, device, e2e_db, fault
    ):
        plan = await _stock_plan(api, superuser_headers)
        device.faults.add(fault)
        response = await api.post(
            f"/api/v1/printers/{device.printer.id}/send",
            headers=superuser_headers,
            json={"file_id": device.artifact.id, "start_print": True, **plan},
        )

        assert response.status_code == 502, response.text
        assert response.json()["detail"] == UNKNOWN
        device.finish_print()
        device.faults.clear()
        repeated = await _send_directly(api, superuser_headers, device, "send")

        assert repeated.status_code == 409, repeated.text
        assert device.starts == [204]
        lease = _lease(e2e_db, device)
        assert lease is not None
        _assert_held(e2e_db, device, lease.job_id)
        reservation = e2e_db.exec(
            select(SpoolReservationAttempt).where(
                SpoolReservationAttempt.job_id == lease.job_id
            )
        ).one()
        assert reservation.state is StockAttemptState.COMMAND_PENDING

    async def test_keeps_the_hold_while_the_printer_reports_the_print(
        self, api, superuser_headers, device, e2e_db
    ):
        job_id = await _enqueue(api, superuser_headers, device)
        device.faults.add(Fault.TRUNCATED_START)
        assert await _dispatch() == job_id
        device.faults.clear()

        for _ in range(2):
            report = await _client_for(device.printer).query_status()
            await app.state.printer_hub._handle_status(
                device.printer.id, report["result"]["status"]
            )
            assert await _dispatch() is None
            _assert_held(e2e_db, device, job_id)
            if device.sim.is_active():
                device.finish_print()

        assert device.starts == [204]

    async def test_an_operator_can_confirm_it_printed(
        self, api, superuser_headers, device, e2e_db
    ):
        job_id = await _enqueue(api, superuser_headers, device)
        device.faults.add(Fault.TRUNCATED_START)
        assert await _dispatch() == job_id

        resolved = await api.post(
            f"{QUEUE}/{job_id}/resolve-dispatch",
            headers=superuser_headers,
            json={"resolution": "printed"},
        )

        assert resolved.status_code == 200, resolved.text
        job = _job(e2e_db, job_id)
        assert (job.state, job.error, job.retryable) == (
            PrintJobState.COMPLETED,
            None,
            False,
        )
        assert _lease(e2e_db, device) is None
        assert device.starts == [204]

    async def test_an_operator_can_release_it_for_another_attempt(
        self, api, superuser_headers, device, e2e_db
    ):
        job_id = await _enqueue(api, superuser_headers, device)
        device.faults.add(Fault.TRUNCATED_START)
        assert await _dispatch() == job_id
        device.faults.clear()
        device.finish_print()

        resolved = await api.post(
            f"{QUEUE}/{job_id}/resolve-dispatch",
            headers=superuser_headers,
            json={"resolution": "did_not_print"},
        )
        assert resolved.status_code == 200, resolved.text
        assert _lease(e2e_db, device) is None
        assert device.starts == [204]
        retry = await api.post(f"{QUEUE}/{job_id}/retry", headers=superuser_headers)
        assert retry.status_code == 200, retry.text

        async with asyncio.timeout(10):
            while (sent := await _dispatch()) is None:
                await asyncio.sleep(0.1)
        assert sent == job_id
        assert _job(e2e_db, job_id).state == PrintJobState.STARTED
        assert device.starts == [204, 204]

    @pytest.mark.parametrize("fault", LOST_REPLIES)
    async def test_retains_the_reserved_material(
        self, api, superuser_headers, spoolman, device, e2e_db, fault
    ):
        job_id = await _enqueue_reserved(api, superuser_headers, device)
        device.faults.add(fault)

        assert await _dispatch() == job_id
        device.faults.clear()
        device.finish_print()
        retry = await api.post(f"{QUEUE}/{job_id}/retry", headers=superuser_headers)

        assert retry.status_code == 400, retry.text
        assert await _dispatch() is None
        assert device.starts == [204]
        _assert_held(e2e_db, device, job_id)
        reservation = e2e_db.exec(
            select(SpoolReservationAttempt).where(
                SpoolReservationAttempt.job_id == job_id
            )
        ).one()
        assert reservation.state is StockAttemptState.COMMAND_PENDING


@pytest.mark.asyncio
class TestSettledStart:
    @pytest.mark.parametrize("reserved", [False, True], ids=["plain", "reserved"])
    async def test_an_acknowledged_start_is_confirmed(
        self, api, superuser_headers, spoolman, device, e2e_db, reserved
    ):
        enqueue = _enqueue_reserved if reserved else _enqueue
        job_id = await enqueue(api, superuser_headers, device)

        assert await _dispatch() == job_id

        job = _job(e2e_db, job_id)
        assert job.state == PrintJobState.STARTED
        assert job.error is None
        assert job.start_confirmed_at is not None
        assert device.starts == [204]

    async def test_a_refused_start_can_be_retried(
        self, api, superuser_headers, device, e2e_db
    ):
        job_id = await _enqueue(api, superuser_headers, device)
        device.faults.add(Fault.START_REFUSED)

        assert await _dispatch() == job_id

        job = _job(e2e_db, job_id)
        assert job.state == PrintJobState.FAILED
        assert job.error == REFUSED[device.printer.provider]
        assert job.retryable
        assert _lease(e2e_db, device) is None
        assert not device.sim.is_active()
        device.faults.clear()
        retry = await api.post(f"{QUEUE}/{job_id}/retry", headers=superuser_headers)
        assert retry.status_code == 200, retry.text
        assert await _dispatch() == job_id
        assert device.starts == [409, 204]

    @pytest.mark.parametrize(
        "fault", [Fault.UNREACHABLE_BEFORE_START, Fault.TRUNCATED_UPLOAD]
    )
    async def test_a_failure_before_the_start_stays_retryable(
        self, api, superuser_headers, device, e2e_db, fault
    ):
        job_id = await _enqueue(api, superuser_headers, device)
        device.faults.add(fault)

        assert await _dispatch() == job_id

        job = _job(e2e_db, job_id)
        assert job.state == PrintJobState.FAILED
        assert job.error == "provider_transport_error"
        assert job.retryable
        assert _lease(e2e_db, device) is None
        assert device.starts == []

    @pytest.mark.parametrize("route", ["send", "start"])
    async def test_a_refused_direct_start_frees_the_printer(
        self, api, superuser_headers, device, e2e_db, route
    ):
        device.faults.add(Fault.START_REFUSED)

        refused = await _send_directly(api, superuser_headers, device, route)

        assert refused.status_code == 502, refused.text
        assert refused.json()["detail"] != UNKNOWN
        assert _lease(e2e_db, device) is None
        device.faults.clear()
        repeated = await _send_directly(api, superuser_headers, device, route)
        assert repeated.status_code in {200, 201}, repeated.text
        assert device.starts == [409, 204]
