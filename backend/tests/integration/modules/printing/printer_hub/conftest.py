"""Feed the hub what a Klipper connection delivers about a material station."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from printstash_core.printers.material_stations import StationTracker

from app.db.models import Printer, PrinterProvider
from app.modules.printing.printer_hub import PrinterHub

StationFrames = Callable[..., None]

_READY = {"webhooks": {"state": "ready"}}


@pytest.fixture
def station_frame(hub: PrinterHub) -> StationFrames:
    """Pass one raw Klipper frame through the client's tracker to the hub.

    ``listed`` starts a new connection to a printer with those objects.
    """
    trackers: dict[int, StationTracker] = {}

    def deliver(
        printer: Printer, frame: dict[str, Any], *, listed: list[str] | None = None
    ) -> None:
        printer_id = printer.id
        assert printer_id is not None
        if listed is not None:
            tracker = StationTracker()
            tracker.announce(listed)
            trackers[printer_id] = tracker
            hub._status_connections[printer_id] = object()
            frame = {**_READY, **frame}
        asyncio.run(
            hub._handle_status(
                printer_id,
                trackers[printer_id].absorb(frame),
                provider=PrinterProvider.MOONRAKER,
                connection=hub._status_connections[printer_id],
            )
        )

    return deliver
