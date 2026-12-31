from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from pydantic import JsonValue

from app.db.models import Printer
from app.db.session import get_session_factory
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_provider import (
    MoonrakerProvider,
    PrinterProviderClient,
)
from app.runtime.realtime import InProcessBus


class _ReadyPrinter(MoonrakerProvider):
    async def query_status(self) -> dict[str, JsonValue]:
        return {"result": {"status": {"webhooks": {"state": "ready"}}}}

    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, JsonValue]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        assert stop_event is not None
        stop_event.set()


def ready_printer(printer: Printer) -> PrinterProviderClient:
    return _ReadyPrinter(printer.moonraker_url)


def build_hub(
    *, provider_builder: Callable[[Printer], PrinterProviderClient] = ready_printer
) -> PrinterHub:
    return PrinterHub(
        InProcessBus(),
        session_factory=get_session_factory(),
        provider_builder=provider_builder,
    )
