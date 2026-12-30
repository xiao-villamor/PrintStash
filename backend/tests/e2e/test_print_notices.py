"""A print nobody saw end is announced as that, by the name the queue shows.

"Print failed" sends someone to throw away a part that may be fine. The printer
restarts here in the middle of a print, so no report ever says how it ended.
"""

from __future__ import annotations

from functools import partial

import pytest
from sqlmodel import Session

from app.db.models import Printer, PrinterStatus
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import (
    build_provider_registry,
    get_provider_client,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests.e2e._jobs import settle
from tests.factories import build_file, build_model, build_printer
from tests.fakes.mock_printer import create_app
from tests.fakes.server import start_server

NOTIFICATIONS = "/api/v1/notifications"


@pytest.fixture
def workshop(e2e_db: Session):
    emulator, device = create_app(print_seconds=600)
    server = start_server(emulator)
    try:
        printer = build_printer(
            e2e_db,
            name="Workshop",
            moonraker_url=server.base_url,
            status=PrinterStatus.READY,
        )
        yield printer, device
    finally:
        server.stop()


async def _hear(session: Session, printer: Printer) -> None:
    session.expire_all()
    client = get_provider_client(printer, registry=build_provider_registry())
    report = await client.query_status()
    await PrinterHub()._handle_status(printer.id, report["result"]["status"])


@pytest.mark.asyncio
class TestPrintNotices:
    async def test_a_print_that_vanishes_is_announced_as_unknown(
        self, api, fakes, superuser_headers, e2e_db, workshop
    ):
        printer, device = workshop
        enabled = await api.put(
            NOTIFICATIONS, json={"enabled": True}, headers=superuser_headers
        )
        assert enabled.is_success, enabled.text
        for target, config in {
            "webhook": {"url": fakes.webhook_url},
            "telegram": {"bot_token": "123:ABC", "chat_id": "42"},
        }.items():
            created = await api.post(
                f"{NOTIFICATIONS}/channels",
                json={
                    "name": target,
                    "target": target,
                    "config": config,
                    "events": ["print_failed"],
                },
                headers=superuser_headers,
            )
            assert created.is_success, created.text
        artifact = build_file(
            e2e_db, build_model(e2e_db, "Flowerpot"), filename="花盆_v2.gcode"
        )
        get_backend().write_bytes(b"G28\n", artifact.path)
        queued = await api.post(
            "/api/v1/fleet/queue",
            json={
                "file_id": artifact.id,
                "strategy": "manual",
                "printer_id": printer.id,
            },
            headers=superuser_headers,
        )
        assert queued.is_success, queued.text
        started = await dispatch_next(
            partial(get_provider_client, registry=build_provider_registry())
        )
        assert started == queued.json()["id"]
        await _hear(e2e_db, printer)

        device.sim.emergency_stop()
        await _hear(e2e_db, printer)
        settle()

        [message] = fakes.recorder.for_target("telegram")
        title, *lines = message.json["text"].splitlines()
        assert title == "⚠️ <b>Print outcome unknown — Workshop</b>"
        assert lines[0] == (
            "What happened: PrintStash did not see how the print ended. "
            "Look at the printer."
        )
        assert "File: 花盆_v2.gcode" in lines
        [hook] = fakes.recorder.for_target("webhook")
        assert hook.json["event"] == "print_failed"
        assert hook.json["data"]["outcome_unknown"] is True
