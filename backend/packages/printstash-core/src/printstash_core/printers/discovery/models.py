"""What a detector may say about a printer it saw, already checked and bounded."""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from ..models import ProviderId

MAX_LABEL = 120
_SERIAL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{3,63}")


class DiscoveryMethod(StrEnum):
    """The four ways a printer can be found on the local network."""

    BAMBU_ANNOUNCEMENTS = "bambu_announcements"
    MDNS = "mdns"
    ELEGOO_BROADCAST = "elegoo_broadcast"
    NETWORK_PROBE = "network_probe"


@dataclass(frozen=True)
class PrinterSighting:
    """One printer seen once.

    ``identity`` is what the machine calls itself when it does (a serial number, a
    mainboard id) and ``host:port`` otherwise. ``address`` is the value the
    provider's connection form takes: a URL, or a bare host.
    """

    provider_id: ProviderId
    method: DiscoveryMethod
    identity: str
    host: str
    port: int
    address: str
    name: str | None = None
    model: str | None = None
    serial: str | None = None
    variant: str | None = None


Report = Callable[[PrinterSighting], None]


def label(value: object) -> str | None:
    """Return announced text fit to show, or ``None`` when it is not.

    Control and bidirectional formatting characters are refused, not stripped: a
    name that carries them was not typed by the owner of a printer.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > MAX_LABEL or not text.isprintable():
        return None
    return text


def serial_number(value: object) -> str | None:
    """Return an announced machine identity, or ``None`` when it is not one."""
    if isinstance(value, str) and _SERIAL.fullmatch(value):
        return value
    return None


def ipv4(value: str) -> str | None:
    """Return the canonical form of an IPv4 literal, or ``None``."""
    try:
        return str(ipaddress.IPv4Address(value))
    except ValueError:
        return None


def http_address(host: str, port: int, path: str = "") -> str:
    """Build the URL of a web interface from an address that already answered."""
    authority = host if port == 80 else f"{host}:{port}"
    return f"http://{authority}{path}"


def json_object(raw: str | bytes) -> dict[str, object] | None:
    """Decode one JSON object from an untrusted peer, or ``None``."""
    try:
        document = json.loads(raw)
    except ValueError, RecursionError:
        return None
    return document if isinstance(document, dict) else None
