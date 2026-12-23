"""A start never replaces the print a printer already has.

Klipper and OctoPrint accept a start while a print is paused and begin the new
file, which loses the paused one. Every way of starting a print therefore has to
ask first. The emulators accept such a start as the printers do, and count what
reaches them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import pytest
from fastapi import FastAPI, Request
from printstash_core_testkit.print_sim import PrintSim
from sqlmodel import Session, select

from app.db.models import (
    File,
    Printer,
    PrinterDispatchLease,
    PrinterProvider,
    PrintJob,
    PrintJobState,
)
from app.modules.printing.printer_jobs import dispatch_next, drain_dispatch_queue
from app.modules.printing.printer_provider import (
    build_provider_registry,
    get_provider_client,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import a_gcode_artifact, build_printer
from tests.fakes import mock_octoprint, mock_printer, mock_prusalink
from tests.fakes.server import start_server

QUEUE = "/api/v1/fleet/queue"
CURRENT = "on-the-bed.gcode"
REMOTE = "existing.gcode"
_ADDRESS = {
    PrinterProvider.MOONRAKER: lambda url: {"moonraker_url": url},
    PrinterProvider.OCTOPRINT: lambda url: {"octoprint_url": url},
    PrinterProvider.PRUSALINK: lambda url: {
        "prusalink_url": url,
        "prusalink_auth_mode": "api_key",
        "prusalink_api_key": "fixture-key",
    },
}


@dataclass
class Device:
    """A printer behind an emulator, and the requests that could change it."""

    printer: Printer
    artifact: File
    sim: PrintSim
    writes: list[str] = field(default_factory=list)
    reads: list[str] = field(default_factory=list)
    after_upload: Callable[[], None] | None = None

    @property
    def print(self) -> tuple[str, str]:
        return self.sim.state, self.sim.filename

    def occupy(self, state: str) -> None:
        self.sim.start(CURRENT)
        if state == "paused":
            self.sim.pause()


def _emulator(provider: PrinterProvider) -> tuple[FastAPI, PrintSim]:
    if provider is PrinterProvider.MOONRAKER:
        emulator, state = mock_printer.create_app(print_seconds=600)
        return emulator, state.sim
    module = mock_octoprint if provider is PrinterProvider.OCTOPRINT else mock_prusalink
    return module.create_app(print_seconds=600)


def _is_upload(request: Request) -> bool:
    return request.method == "PUT" or request.url.path in (
        "/server/files/upload",
        "/api/files/local",
    )


def _install(emulator: FastAPI, device: Device) -> None:
    @emulator.middleware("http")
    async def observe(request: Request, call_next):
        reply = await call_next(request)
        if request.method == "GET":
            device.reads.append(request.url.path)
        else:
            device.writes.append("upload" if _is_upload(request) else "start")
        if _is_upload(request) and device.after_upload is not None:
            device.after_upload()
        return reply


@pytest.fixture(params=list(_ADDRESS))
def device(request, e2e_db: Session) -> Iterator[Device]:
    emulator, sim = _emulator(request.param)
    artifact = a_gcode_artifact(e2e_db, "Next plate")
    get_backend().write_bytes(b"G28\n", artifact.path)
    printer = build_printer(e2e_db, provider=request.param)
    found = Device(printer, artifact, sim)
    _install(emulator, found)
    server = start_server(emulator)
    try:
        for name, value in _ADDRESS[request.param](server.base_url).items():
            setattr(printer, name, value)
        e2e_db.add(printer)
        e2e_db.commit()
        yield found
    finally:
        server.stop()


only_klipper = pytest.mark.parametrize(
    "device", [PrinterProvider.MOONRAKER], indirect=True
)


def _client_for(printer: Printer):
    return get_provider_client(printer, registry=build_provider_registry())


async def _start(api, headers, device: Device, route: str):
    return await api.post(
        f"/api/v1/printers/{device.printer.id}/{route}",
        headers=headers,
        json={"file_id": device.artifact.id, "start_print": True}
        if route == "send"
        else {"remote_filename": REMOTE},
    )


async def _enqueue(api, headers, device: Device, printer: Printer | None = None) -> int:
    target = printer or device.printer
    response = await api.post(
        QUEUE,
        headers=headers,
        json={
            "file_id": device.artifact.id,
            "strategy": "manual",
            "printer_id": target.id,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _job(session: Session, job_id: int) -> PrintJob:
    return session.get_one(PrintJob, job_id, populate_existing=True)


def _leases(session: Session) -> list[int]:
    session.expire_all()
    return list(session.exec(select(PrinterDispatchLease.job_id)).all())


@pytest.mark.asyncio
class TestStartOnOccupiedPrinter:
    @pytest.mark.parametrize("state", ["paused", "printing"])
    @pytest.mark.parametrize("route", ["send", "start"])
    async def test_a_direct_start_leaves_the_current_print(
        self, api, superuser_headers, e2e_db, device, route, state
    ) -> None:
        device.occupy(state)

        refused = await _start(api, superuser_headers, device, route)

        assert (refused.status_code, refused.json()["detail"]) == (409, "printer_busy")
        assert device.print == (state, CURRENT)
        assert device.writes == []
        assert _leases(e2e_db) == []

    @pytest.mark.parametrize("state", ["paused", "printing"])
    async def test_a_queued_job_waits_for_the_current_print(
        self, api, superuser_headers, e2e_db, device, state
    ) -> None:
        device.occupy(state)
        job_id = await _enqueue(api, superuser_headers, device)

        assert await dispatch_next(_client_for) is None

        waiting = _job(e2e_db, job_id)
        assert (waiting.state, waiting.error, waiting.hold_reason) == (
            PrintJobState.QUEUED,
            None,
            None,
        )
        assert waiting.finished_at is None
        assert device.print == (state, CURRENT)
        assert device.writes == []
        assert _leases(e2e_db) == []

        device.sim.cancel()

        assert await dispatch_next(_client_for) == job_id
        assert device.writes == ["upload", "start"]
        assert device.print == ("printing", _job(e2e_db, job_id).remote_filename)

    @only_klipper
    async def test_a_slice_asks_a_busy_printer_once(
        self, api, superuser_headers, device
    ) -> None:
        device.occupy("paused")
        for _ in range(3):
            await _enqueue(api, superuser_headers, device)

        assert await drain_dispatch_queue(_client_for, budget_seconds=30) == 0

        assert device.reads.count("/printer/objects/query") == 1

    @only_klipper
    async def test_a_busy_printer_does_not_hold_up_another(
        self, api, superuser_headers, e2e_db, device
    ) -> None:
        device.occupy("paused")
        emulator, free = _emulator(PrinterProvider.MOONRAKER)
        server = start_server(emulator)
        try:
            other = build_printer(e2e_db, moonraker_url=server.base_url)
            waiting = await _enqueue(api, superuser_headers, device)
            next_job = await _enqueue(api, superuser_headers, device, other)

            assert await dispatch_next(_client_for) == next_job

            assert free.state == "printing"
            assert _job(e2e_db, waiting).state == PrintJobState.QUEUED
            assert device.print == ("paused", CURRENT)
        finally:
            server.stop()

    @pytest.mark.parametrize("state", ["paused", "printing"])
    async def test_an_upload_alone_still_reaches_a_busy_printer(
        self, api, superuser_headers, device, state
    ) -> None:
        device.occupy(state)

        sent = await api.post(
            f"/api/v1/printers/{device.printer.id}/send",
            headers=superuser_headers,
            json={"file_id": device.artifact.id},
        )

        assert sent.status_code == 200, sent.text
        assert device.writes == ["upload"]
        assert device.print == (state, CURRENT)


@pytest.mark.asyncio
class TestPrintBegunDuringTheTransfer:
    """Someone starts a file at the printer while PrintStash uploads another."""

    async def test_a_direct_send_does_not_start(
        self, api, superuser_headers, e2e_db, device
    ) -> None:
        device.after_upload = lambda: device.occupy("paused")

        refused = await _start(api, superuser_headers, device, "send")

        assert (refused.status_code, refused.json()["detail"]) == (409, "printer_busy")
        assert device.writes == ["upload"]
        assert device.print == ("paused", CURRENT)
        [job] = e2e_db.exec(select(PrintJob)).all()
        assert (job.state, job.error) == (PrintJobState.FAILED, "printer_busy")
        assert _leases(e2e_db) == []

    async def test_a_queued_job_goes_back_to_wait(
        self, api, superuser_headers, e2e_db, device
    ) -> None:
        device.after_upload = lambda: device.occupy("paused")
        job_id = await _enqueue(api, superuser_headers, device)

        assert await dispatch_next(_client_for) is None

        assert device.writes == ["upload"]
        assert device.print == ("paused", CURRENT)
        assert _job(e2e_db, job_id).state == PrintJobState.QUEUED
        assert _leases(e2e_db) == []
