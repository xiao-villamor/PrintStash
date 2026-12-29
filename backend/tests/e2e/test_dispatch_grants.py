"""From a printer PrintStash only watches to a finished queue delivery.

The emulator speaks the printer's own protocol over a real socket, so a queued
file arrives and starts only if the permission given through the API reaches the
queue. The other direction matters as much: a permission withdrawn while the
file travels must stop the start, and the job must say so instead of claiming
that nobody knows what the printer did.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine
from contextvars import copy_context
from dataclasses import dataclass
from typing import Any

import pytest
import pytest_asyncio
from fastapi import Request, Response
from printstash_core_testkit import mock_flashforge, mock_raise3d

from app.db.models import PrintJob, PrintJobState
from app.main import app
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import build_provider_registry
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import a_gcode_artifact, content
from tests.fakes.server import start_server


@dataclass
class Workshop:
    """A Raise3D printer registered through the API, and what happens to it."""

    api: Any
    headers: dict[str, str]
    device: mock_raise3d.Raise3DDevice
    printer: dict[str, Any]
    after_upload: Callable[[], Coroutine[Any, Any, None]] | None = None

    @property
    def grant_path(self) -> str:
        return f"/api/v1/printers/{self.printer['id']}/dispatch-grant"

    async def allow(self) -> None:
        response = await self.api.put(
            self.grant_path,
            headers=self.headers,
            json={"address": self.printer["raise3d_url"]},
        )
        assert response.status_code == 200, response.text
        assert response.json()["state"] == "granted"

    async def withdraw(self) -> None:
        response = await self.api.delete(self.grant_path, headers=self.headers)
        assert response.status_code == 200, response.text

    async def queue(self, file_id: int | None) -> Any:
        return await self.api.post(
            "/api/v1/fleet/queue",
            headers=self.headers,
            json={"file_id": file_id, "printer_id": self.printer["id"]},
        )


async def register(api, headers, **connection: str) -> dict[str, Any]:
    response = await api.post(
        "/api/v1/printers", headers=headers, json={"name": "Workshop", **connection}
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest_asyncio.fixture
async def workshop(api, superuser_headers) -> AsyncIterator[Workshop]:
    emulator, device = mock_raise3d.create_app(allow_writes=True)
    device.status = "idle"
    application, database = asyncio.get_running_loop(), copy_context()

    @emulator.middleware("http")
    async def observe_upload(request: Request, call_next) -> Response:
        response = await call_next(request)
        if request.url.path.endswith("/upload") and place.after_upload is not None:
            await asyncio.wrap_future(
                database.run(
                    asyncio.run_coroutine_threadsafe, place.after_upload(), application
                )
            )
        return response

    server = start_server(emulator)
    try:
        printer = await register(
            api,
            superuser_headers,
            provider="raise3d",
            raise3d_url=server.base_url,
            raise3d_password=device.password,
        )
        place = Workshop(api, superuser_headers, device, printer)
        yield place
    finally:
        await app.state.printer_hub.stop_all()
        server.stop()


@pytest.fixture
def sliced(e2e_db):
    revision = a_gcode_artifact(e2e_db, "native")
    get_backend().write_bytes(content.gcode(), revision.path)
    return revision


class TestDispatchGrants:
    @pytest.mark.asyncio
    async def test_an_allowed_printer_prints_from_the_queue(
        self, workshop: Workshop, sliced
    ) -> None:
        await workshop.allow()

        queued = await workshop.queue(sliced.id)
        assert queued.status_code == 201, queued.text
        await dispatch_next(build_provider_registry())

        assert workshop.device.uploaded == content.gcode()
        assert workshop.device.starts == 1
        response = await workshop.api.post(
            f"/api/v1/printers/{workshop.printer['id']}/pause",
            headers=workshop.headers,
        )
        assert response.is_success, response.text
        assert workshop.device.status == "paused"

    @pytest.mark.asyncio
    async def test_a_withdrawn_printer_receives_nothing(
        self, workshop: Workshop, sliced
    ) -> None:
        await workshop.allow()
        queued = await workshop.queue(sliced.id)
        assert queued.status_code == 201, queued.text
        await workshop.withdraw()

        await dispatch_next(build_provider_registry())

        assert workshop.device.uploaded == b""
        assert workshop.device.starts == 0

    @pytest.mark.asyncio
    async def test_a_withdrawal_during_the_transfer_stops_the_start(
        self, workshop: Workshop, sliced, e2e_db
    ) -> None:
        await workshop.allow()
        queued = await workshop.queue(sliced.id)
        assert queued.status_code == 201, queued.text
        workshop.after_upload = workshop.withdraw

        await dispatch_next(build_provider_registry())

        job = e2e_db.get_one(PrintJob, queued.json()["id"], populate_existing=True)
        assert workshop.device.uploaded == content.gcode()
        assert workshop.device.starts == 0
        assert (job.state, job.error) == (PrintJobState.FAILED, "dispatch_not_allowed")

    @pytest.mark.asyncio
    async def test_an_unsupported_model_stays_read_only(
        self, api, superuser_headers
    ) -> None:
        emulator, device = mock_flashforge.create_app("ad5x")
        server = start_server(emulator)
        try:
            printer = await register(
                api,
                superuser_headers,
                provider="flashforge",
                flashforge_url=server.base_url,
                flashforge_serial=device.serial,
                flashforge_check_code=device.check_code,
            )

            response = await api.put(
                f"/api/v1/printers/{printer['id']}/dispatch-grant",
                headers=superuser_headers,
                json={"address": server.base_url},
            )

            assert response.status_code == 409
            assert response.json()["detail"] == "dispatch_model_unsupported"
            current = await api.get(
                f"/api/v1/printers/{printer['id']}", headers=superuser_headers
            )
            assert current.json()["capabilities"]["can_start"] is False
        finally:
            await app.state.printer_hub.stop_all()
            server.stop()
