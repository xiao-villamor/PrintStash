"""Run a scripted printer's hub session to its own end, however slow the machine.

The hub answers any failure of a session by connecting again, for ever. A clock
around it therefore reports a slow runner and a broken session alike, and hides
what broke. Counting connections tells them apart: the script knows how many it
serves, so one more is the failure, and the printer row says why.
"""

from __future__ import annotations

import asyncio

import pytest

from app.db.models import Printer
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_provider import PrinterProviderClient


async def run_session(
    hub: PrinterHub,
    printer_id: int,
    *,
    connections: int = 1,
    stop: asyncio.Event | None = None,
) -> None:
    """Return once the scripted provider stops the hub, within ``connections``."""
    connect = hub._provider_builder
    assert connect is not None
    served = 0

    def build(printer: Printer) -> PrinterProviderClient:
        nonlocal served
        if printer.id != printer_id:
            return connect(printer)
        if served == connections:
            pytest.fail(
                f"the hub connected again after {served} session(s) instead of "
                f"finishing; its last error was {printer.last_error!r}"
            )
        served += 1
        return connect(printer)

    hub._provider_builder = build
    await hub._run_printer(printer_id, stop or asyncio.Event())
