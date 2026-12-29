"""Deployment-level opt-in for one saved printer at its configured address."""

from dataclasses import replace

from printstash_core.printers import (
    Capability,
    PrintArtifactFormat,
    ProviderCapabilities,
)
from printstash_core.printers.bambu_families import family_capabilities

from app.core.config import settings
from app.db.models import Printer, PrinterProvider


def authorization(printer: Printer) -> str | None:
    bindings = settings.frozen.native_printer_queues
    if not bindings or printer.id is None:
        return None
    match printer.provider:
        case PrinterProvider.RAISE3D:
            url = printer.raise3d_url if printer.raise3d_password else None
        case PrinterProvider.DUET:
            url = printer.duet_url
        case PrinterProvider.FLASHFORGE:
            url = (
                printer.flashforge_url
                if printer.flashforge_check_code and printer.flashforge_serial
                else None
            )
        case PrinterProvider.ULTIMAKER:
            url = printer.ultimaker_url
        case PrinterProvider.CREALITY_LAN:
            url = printer.creality_url
        case _:
            return None
    if not url:
        return None
    entry = bindings.get(f"{printer.provider.value}:{printer.id}:{url}")
    if entry is None:
        return None
    value = entry.get_secret_value()
    if printer.provider == PrinterProvider.ULTIMAKER:
        user, _, key = value.partition(":")
        return value if user and key else None
    return value if value == "enabled" else None


def effective_capabilities(
    printer: Printer, base: ProviderCapabilities
) -> ProviderCapabilities:
    if printer.provider == PrinterProvider.BAMBU_LAN:
        return family_capabilities(printer.bambu_serial or "", base)
    if authorization(printer) is None or not base.supports(Capability.LIVE_STATUS):
        return base
    actions = {Capability.START, Capability.UPLOAD}
    actions.update({Capability.PAUSE, Capability.RESUME, Capability.CANCEL})
    return replace(
        base,
        supported=base.supported | actions,
        accepted_print_formats=frozenset({PrintArtifactFormat.GCODE_TEXT}),
    )
