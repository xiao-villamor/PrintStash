"""A start that Rinkhals refuses too late never becomes a second print.

Rinkhals hands a start to the printer's own firmware and answers 400 when that
stays silent, although the print may be running. Everywhere else in Klipper a 400
says that nothing started, so the queue offers a retry. On an Anycubic that retry
could print onto the part already on the plate.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass

import pytest
from printstash_core_testkit.printer_faults import StartReply
from sqlmodel import Session

from app.db.models import File, Printer, PrinterDispatchLease, PrintJob, PrintJobState
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import (
    build_provider_registry,
    get_provider_client,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import a_gcode_artifact, build_printer
from tests.fakes import mock_printer
from tests.fakes.server import start_server

QUEUE = "/api/v1/fleet/queue"
UNKNOWN = "dispatch_outcome_unknown"


@dataclass
class Kobra:
    """One printer behind the emulator, whose first start answers 400."""

    db: Session
    printer: Printer
    artifact: File
    device: mock_printer.MockState

    def starts(self) -> int:
        return sum(item["command"] == "start" for item in self.device.received)

    def job(self, job_id: int) -> PrintJob:
        return self.db.get_one(PrintJob, job_id, populate_existing=True)

    def held_for(self) -> int | None:
        self.db.expire_all()
        lease = self.db.get(PrinterDispatchLease, self.printer.id)
        return None if lease is None else lease.job_id


@pytest.fixture
def kobra(e2e_db: Session) -> Iterator[Callable[[str | None], Kobra]]:
    with ExitStack() as stack:

        def connect(variant: str | None) -> Kobra:
            app, device = mock_printer.create_app(
                print_seconds=600,
                native_spoolman=False,
                start_replies=[StartReply.REFUSED_AFTER_START],
            )
            server = start_server(app)
            stack.callback(server.stop)
            printer = build_printer(
                e2e_db, provider_variant=variant, moonraker_url=server.base_url
            )
            artifact = a_gcode_artifact(e2e_db, "Kobra plate")
            get_backend().write_bytes(b"G28\n", artifact.path)
            return Kobra(e2e_db, printer, artifact, device)

        yield connect


async def _enqueue(api, headers, kobra: Kobra) -> int:
    response = await api.post(
        QUEUE,
        headers=headers,
        json={
            "file_id": kobra.artifact.id,
            "strategy": "manual",
            "printer_id": kobra.printer.id,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _dispatch() -> int | None:
    registry = build_provider_registry()
    return await dispatch_next(lambda row: get_provider_client(row, registry=registry))


@pytest.mark.asyncio
class TestRinkhalsStart:
    async def test_refuses_to_retry_a_queued_start_answered_400(
        self, api, superuser_headers, kobra
    ):
        printer = kobra("anycubic_rinkhals")
        job_id = await _enqueue(api, superuser_headers, printer)

        assert await _dispatch() == job_id
        assert printer.device.sim.is_active()
        retry = await api.post(f"{QUEUE}/{job_id}/retry", headers=superuser_headers)
        redispatched = await _dispatch()

        job = printer.job(job_id)
        assert (job.state, job.error, job.retryable) == (
            PrintJobState.FAILED,
            UNKNOWN,
            False,
        )
        assert printer.held_for() == job_id
        assert retry.status_code == 400, retry.text
        assert retry.json()["detail"] == "queue_job_not_retryable"
        assert redispatched is None
        assert printer.starts() == 1

    async def test_holds_the_printer_after_a_direct_start_answered_400(
        self, api, superuser_headers, kobra
    ):
        printer = kobra("anycubic_rinkhals")

        response = await api.post(
            f"/api/v1/printers/{printer.printer.id}/send",
            headers=superuser_headers,
            json={"file_id": printer.artifact.id, "start_print": True},
        )

        assert response.status_code == 502, response.text
        assert response.json()["detail"] == UNKNOWN
        assert printer.held_for() is not None
        assert printer.starts() == 1

    async def test_holds_a_printer_that_was_added_as_generic(
        self, api, superuser_headers, kobra
    ):
        printer = kobra(None)
        changed = await api.patch(
            f"/api/v1/printers/{printer.printer.id}",
            headers=superuser_headers,
            json={"provider_variant": "anycubic_rinkhals"},
        )
        assert changed.status_code == 200, changed.text
        job_id = await _enqueue(api, superuser_headers, printer)

        assert await _dispatch() == job_id
        blocked = await api.patch(
            f"/api/v1/printers/{printer.printer.id}",
            headers=superuser_headers,
            json={"provider_variant": None},
        )

        assert printer.job(job_id).error == UNKNOWN
        assert printer.held_for() == job_id
        assert blocked.status_code == 409, blocked.text
        assert printer.starts() == 1

    async def test_an_operator_releases_the_printer(
        self, api, superuser_headers, kobra
    ):
        printer = kobra("anycubic_rinkhals")
        job_id = await _enqueue(api, superuser_headers, printer)
        assert await _dispatch() == job_id

        resolved = await api.post(
            f"{QUEUE}/{job_id}/resolve-dispatch",
            headers=superuser_headers,
            json={"resolution": "printed"},
        )

        assert resolved.status_code == 200, resolved.text
        assert printer.job(job_id).state == PrintJobState.COMPLETED
        assert printer.held_for() is None
        assert printer.starts() == 1

    @pytest.mark.parametrize("variant", [None, "qidi", "creality_k2"])
    async def test_a_400_still_frees_any_other_klipper_printer(
        self, api, superuser_headers, kobra, variant
    ):
        printer = kobra(variant)
        job_id = await _enqueue(api, superuser_headers, printer)

        assert await _dispatch() == job_id

        job = printer.job(job_id)
        assert job.state == PrintJobState.FAILED
        assert job.error != UNKNOWN
        assert job.retryable
        assert printer.held_for() is None
