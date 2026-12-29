"""Whether a printer that PrintStash only watches may also receive commands."""

import json
from dataclasses import dataclass, replace
from enum import StrEnum
from hmac import compare_digest

from printstash_core.printers import (
    Capability,
    PrintArtifactFormat,
    ProviderCapabilities,
    ProviderError,
)
from printstash_core.printers.bambu_families import family_capabilities

from app.core.config import settings
from app.core.secrets import secret_digest
from app.db.models import Printer, PrinterDispatchGrant, PrinterProvider
from app.db.session import get_session_factory

DISPATCH_NOT_ALLOWED = "dispatch_not_allowed"


class GrantSource(StrEnum):
    SERVER = "server"
    PRINTER = "printer"


@dataclass(frozen=True)
class Authorization:
    """Permission to send to one printer. Only UltiMaker carries a pairing."""

    source: GrantSource
    pairing: str = ""


@dataclass(frozen=True)
class _Connection:
    address: str
    serial: str = ""
    credential: str = ""


def _connection(printer: Printer) -> _Connection | None:
    match printer.provider:
        case PrinterProvider.RAISE3D if printer.raise3d_url:
            if printer.raise3d_password:
                return _Connection(
                    printer.raise3d_url, credential=printer.raise3d_password
                )
        case PrinterProvider.DUET if printer.duet_url:
            return _Connection(printer.duet_url, credential=printer.duet_password or "")
        case PrinterProvider.FLASHFORGE if printer.flashforge_url:
            if printer.flashforge_serial and printer.flashforge_check_code:
                return _Connection(
                    printer.flashforge_url,
                    serial=printer.flashforge_serial,
                    credential=printer.flashforge_check_code,
                )
        case PrinterProvider.ULTIMAKER if printer.ultimaker_url:
            return _Connection(printer.ultimaker_url)
        case PrinterProvider.CREALITY_LAN if printer.creality_url:
            return _Connection(printer.creality_url)
    return None


def connection_address(printer: Printer) -> str | None:
    """The saved address, once everything the connection needs is saved."""
    connection = _connection(printer)
    return None if connection is None else connection.address


def connection_digest(printer: Printer) -> str | None:
    """Recognise the whole connection: provider, address, serial and credential."""
    connection = _connection(printer)
    if connection is None:
        return None
    return secret_digest(
        json.dumps(
            [
                printer.provider.value,
                connection.address,
                connection.serial,
                connection.credential,
            ]
        )
    )


def _server_authorization(printer: Printer) -> Authorization | None:
    bindings = settings.frozen.native_printer_queues
    if not bindings or printer.id is None:
        return None
    address = connection_address(printer)
    entry = bindings.get(f"{printer.provider.value}:{printer.id}:{address}")
    if address is None or entry is None:
        return None
    value = entry.get_secret_value()
    if printer.provider == PrinterProvider.ULTIMAKER:
        user, _, key = value.partition(":")
        return Authorization(GrantSource.SERVER, value) if user and key else None
    return Authorization(GrantSource.SERVER) if value == "enabled" else None


def _is_granted(printer: Printer) -> bool:
    if printer.dispatch_grant is None or printer.provider == PrinterProvider.ULTIMAKER:
        return False
    current = connection_digest(printer)
    return current is not None and compare_digest(current, printer.dispatch_grant)


def authorization(printer: Printer) -> Authorization | None:
    """Who allowed commands to this printer at its current connection.

    The printer's own grant is named first, so withdrawing it shows a server
    entry that still applies.
    """
    if _is_granted(printer):
        return Authorization(GrantSource.PRINTER)
    return _server_authorization(printer)


def require_standing_grant(printer_id: int, digest: str) -> None:
    """Refuse a start when the grant it was prepared under is gone."""
    with get_session_factory().scoped_session() as session:
        grant = session.get(PrinterDispatchGrant, printer_id)
        if grant is None or not compare_digest(grant.connection_digest, digest):
            raise ProviderError(DISPATCH_NOT_ALLOWED, code=DISPATCH_NOT_ALLOWED)


def effective_capabilities(
    printer: Printer, base: ProviderCapabilities
) -> ProviderCapabilities:
    if printer.provider == PrinterProvider.BAMBU_LAN:
        return family_capabilities(printer.bambu_serial or "", base)
    if not base.supports(Capability.LIVE_STATUS) or authorization(printer) is None:
        return base
    actions = {Capability.START, Capability.UPLOAD}
    actions.update({Capability.PAUSE, Capability.RESUME, Capability.CANCEL})
    return replace(
        base,
        supported=base.supported | actions,
        accepted_print_formats=frozenset({PrintArtifactFormat.GCODE_TEXT}),
    )
