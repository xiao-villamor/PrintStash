"""Hear Bambu Lab printers announce themselves.

A printer sends an SSDP-shaped ``NOTIFY`` every few seconds, to a port of its own and
not to the standard 1900. Nothing is ever sent back.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
from collections.abc import Sequence
from types import MappingProxyType

from ..models import ProviderId
from .datagrams import datagrams, udp_socket
from .models import DiscoveryMethod, PrinterSighting, Report, ipv4, label, serial_number

ANNOUNCEMENT_PORTS = (2021, 1990)
_MULTICAST_GROUP = "239.255.255.250"
_DEVICE_TYPE = "urn:bambulab-com:device:3dprinter:1"
_MQTT_PORT = 8883
_MAX_HEADERS = 40
_MODELS = MappingProxyType(
    {
        "3DPrinter-X1-Carbon": "Bambu Lab X1 Carbon",
        "BL-P001": "Bambu Lab X1 Carbon",
        "3DPrinter-X1": "Bambu Lab X1",
        "BL-P002": "Bambu Lab X1",
        "C13": "Bambu Lab X1E",
        "C11": "Bambu Lab P1P",
        "C12": "Bambu Lab P1S",
        "N1": "Bambu Lab A1 mini",
        "N2S": "Bambu Lab A1",
        "O1D": "Bambu Lab H2D",
    }
)


def _headers(datagram: bytes) -> dict[str, str] | None:
    try:
        lines = datagram.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return None
    if not lines or not lines[0].startswith("NOTIFY ") or len(lines) > _MAX_HEADERS:
        return None
    pairs = [line.partition(":") for line in lines[1:]]
    return {name.strip().lower(): value.strip() for name, _, value in pairs if name}


def bambu_announcement(datagram: bytes, source: str) -> PrinterSighting | None:
    """Read one announcement, only when it points to the address that sent it."""
    headers = _headers(datagram)
    if headers is None or headers.get("nt") != _DEVICE_TYPE:
        return None
    host = ipv4(source)
    serial = serial_number(headers.get("usn"))
    if host is None or serial is None or headers.get("location") != host:
        return None
    code = headers.get("devmodel.bambu.com")
    return PrinterSighting(
        provider_id=ProviderId.BAMBU_LAN,
        method=DiscoveryMethod.BAMBU_ANNOUNCEMENTS,
        identity=serial,
        host=host,
        port=_MQTT_PORT,
        address=host,
        name=label(headers.get("devname.bambu.com")),
        model=None if code is None else _MODELS.get(code),
        serial=serial,
    )


def _join(opened: socket.socket, interfaces: Sequence[str]) -> None:
    for interface in interfaces:
        membership = socket.inet_aton(_MULTICAST_GROUP) + socket.inet_aton(interface)
        with contextlib.suppress(OSError):
            opened.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)


async def listen_for_bambu(
    report: Report,
    *,
    seconds: float,
    interfaces: Sequence[str],
    ports: Sequence[int] = ANNOUNCEMENT_PORTS,
) -> None:
    """Listen for a while. ``OSError`` means a port could not be opened."""

    def receive(data: bytes, source: str) -> None:
        sighting = bambu_announcement(data, source)
        if sighting is not None:
            report(sighting)

    async with contextlib.AsyncExitStack() as stack:
        for port in ports:
            opened = udp_socket(port=port)
            _join(opened, interfaces)
            await stack.enter_async_context(datagrams(opened, receive))
        await asyncio.sleep(seconds)
