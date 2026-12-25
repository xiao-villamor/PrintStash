"""A local Moonraker client that records which printer the dispatcher contacts."""

from unittest.mock import AsyncMock

from printstash_core.printers import LastRun, ProviderCapabilities

from app.db.models import Printer, PrinterProvider
from app.modules.printing.printer_provider import (
    MoonrakerProvider,
    PrinterProviderRegistry,
)


class ReadyPrinter:
    def __init__(self, registry: PrinterProviderRegistry):
        self.registry = registry
        self.contacted: list[int] = []
        self.client = AsyncMock(spec=MoonrakerProvider)
        self.client.capabilities = registry.capabilities(PrinterProvider.MOONRAKER)
        self.client.last_run.return_value = LastRun(
            state="standby", filename=None, history_empty=True
        )

    def capabilities(self, provider: PrinterProvider) -> ProviderCapabilities:
        return self.registry.capabilities(provider)

    def __call__(self, row: Printer):
        assert row.id is not None
        self.contacted.append(row.id)
        return self.client
