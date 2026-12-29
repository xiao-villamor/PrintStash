"""Whether PrintStash can turn a printer's configured address into an IP.

A printer that cannot be found by name fails every later check with a generic
transport error, which reads like a firewall or a powered-off printer. The
common cause in a container is narrower: names ending in ``.local`` are
resolved with multicast DNS, which does not cross Docker's bridge network, so
they never resolve there. On the local network :mod:`.local_names` finds them.
Diagnostics run this check first so the operator sees that reason, and the fix
(use the printer's IP address), instead.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from enum import StrEnum
from urllib.parse import urlsplit

from printstash_core.printers import ProviderError
from printstash_core.printers.dialing import dial_host_async, is_local_name

from app.db.models import Printer, PrinterProvider


class AddressFailure(StrEnum):
    """Why a configured printer address did not resolve."""

    HOST_UNRESOLVED = "printer_host_unresolved"
    MDNS_HOST_UNRESOLVED = "printer_mdns_host_unresolved"


_ADDRESS_FIELD: dict[PrinterProvider, str] = {
    PrinterProvider.MOONRAKER: "moonraker_url",
    PrinterProvider.BAMBU_LAN: "bambu_host",
    PrinterProvider.PRUSALINK: "prusalink_url",
    PrinterProvider.ELEGOO_CENTAURI: "elegoo_centauri_host",
    PrinterProvider.OCTOPRINT: "octoprint_url",
    PrinterProvider.CREALITY_LAN: "creality_url",
    PrinterProvider.ULTIMAKER: "ultimaker_url",
    PrinterProvider.RAISE3D: "raise3d_url",
    PrinterProvider.DUET: "duet_url",
    PrinterProvider.FLASHFORGE: "flashforge_url",
}


def printer_hostname(printer: Printer) -> str:
    """Return the host part of the provider's configured address.

    URL fields (``http://mk4.local:80``) and bare host fields
    (``192.168.1.50``, ``fe80::1``) both yield just the host.
    """

    value = str(getattr(printer, _ADDRESS_FIELD[printer.provider]) or "").strip()
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        pass
    hostname = urlsplit(value if "://" in value else f"//{value}").hostname
    if not hostname:
        raise ValueError(f"printer {printer.id} has no address to resolve")
    return hostname


def printer_port(printer: Printer) -> int | None:
    """Return the port of a configured URL, or ``None`` for a bare host."""

    address = urlsplit(str(getattr(printer, _ADDRESS_FIELD[printer.provider]) or ""))
    if address.scheme == "https":
        return address.port or 443
    if address.scheme in ("http", "ws"):
        return address.port or 80
    return None


async def _system_resolve(host: str) -> object:
    return await asyncio.get_running_loop().getaddrinfo(
        host, None, type=socket.SOCK_STREAM
    )


async def check_printer_address(printer: Printer) -> None:
    """Raise a ``ProviderError`` naming the reason when the address does not resolve."""

    try:
        host = printer_hostname(printer)
    except ValueError as exc:
        raise ProviderError(
            "malformed address", code=AddressFailure.HOST_UNRESOLVED.value
        ) from exc
    try:
        ipaddress.ip_address(host)
        return
    except ValueError:
        pass
    if await dial_host_async(host) != host:
        return
    try:
        await _system_resolve(host)
    except (socket.gaierror, UnicodeError) as exc:
        failure = (
            AddressFailure.MDNS_HOST_UNRESOLVED
            if is_local_name(host)
            else AddressFailure.HOST_UNRESOLVED
        )
        raise ProviderError(host, code=failure.value) from exc
