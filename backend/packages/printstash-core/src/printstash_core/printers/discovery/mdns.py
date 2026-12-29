"""Ask the local network for OctoPrint, Moonraker and PrusaLink by multicast DNS.

The questions leave from an ordinary port, so nothing has to own port 5353 and every
answer arrives with the address of the machine that sent it. That address is the one
reported: whatever address the answer claims for itself is ignored.
"""

# pyright: reportPrivateImportUsage=false

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncGenerator, Iterable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from types import MappingProxyType

from zeroconf import (
    DNSIncoming,
    DNSOutgoing,
    DNSPointer,
    DNSQuestion,
    DNSService,
    DNSText,
)

from ..models import ProviderId
from .datagrams import Receive, datagrams, udp_socket
from .models import DiscoveryMethod, PrinterSighting, Report, http_address, ipv4, label
from .prusalink_service import PRUSALINK_SERVICE, is_prusa_connect, packets_of

MDNS_GROUP = ("224.0.0.251", 5353)
_QUERY, _IN = 0x0000, 1
_PTR, _TXT, _SRV = 12, 16, 33
_MULTICAST_TTL = 255
_ASK_AT = (0.0, 1.0, 2.0)
_MAX_INSTANCES = 256
_MAX_NAME_PART = 63
_SERVICES = MappingProxyType(
    {
        "_octoprint._tcp.local.": ProviderId.OCTOPRINT,
        "_moonraker._tcp.local.": ProviderId.MOONRAKER,
        PRUSALINK_SERVICE: ProviderId.PRUSALINK,
    }
)
_PATH_CHARACTERS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/"
)
_MAX_PATH = 200
_PRUSALINK_NAME = "PrusaLink at "


@dataclass
class _Instance:
    provider: ProviderId
    port: int | None = None
    text: dict[str, str] | None = None


@dataclass
class ServiceAnswers:
    """Assemble services from answers that may arrive in several packets."""

    _instances: dict[tuple[str, str], _Instance] = field(default_factory=dict)

    def read(self, packet: bytes, source: str) -> list[PrinterSighting]:
        """Take one packet and return the services it completed."""
        host = ipv4(source)
        incoming = DNSIncoming(packet)
        if host is None or not incoming.valid or not incoming.is_response():
            return []
        records = incoming.answers()
        for record in records:
            if isinstance(record, DNSPointer):
                self._announce(host, record.name, record.alias)
        changed: dict[str, _Instance] = {}
        for record in records:
            instance = self._instances.get((host, record.name.lower()))
            if instance is None:
                continue
            if isinstance(record, DNSService):
                instance.port = record.port
                changed[record.name] = instance
            elif isinstance(record, DNSText):
                instance.text = _text_fields(record.text)
                changed[record.name] = instance
        found = (_service(host, name, instance) for name, instance in changed.items())
        return [sighting for sighting in found if sighting is not None]

    def unanswered(self) -> list[str]:
        """Name the services announced without the rest of their description.

        A name that is not UTF-8 grows when it is read, and may no longer fit a question.
        """
        return [
            name
            for (_, name), instance in self._instances.items()
            if (instance.port is None or instance.text is None)
            and all(len(part.encode()) <= _MAX_NAME_PART for part in name.split("."))
        ]

    def _announce(self, host: str, service: str, name: str) -> None:
        provider = _SERVICES.get(service.lower())
        key = (host, name.lower())
        if (
            provider is None
            or not key[1].endswith(f".{service.lower()}")
            or len(self._instances) >= _MAX_INSTANCES
        ):
            return
        self._instances.setdefault(key, _Instance(provider))


def _text_fields(raw: bytes) -> dict[str, str]:
    fields: dict[str, str] = {}
    position = 0
    while position < len(raw):
        end = position + 1 + raw[position]
        name, found, value = raw[position + 1 : end].partition(b"=")
        position = end
        if found:
            try:
                fields.setdefault(name.decode("ascii").lower(), value.decode("utf-8"))
            except UnicodeDecodeError:
                continue
    return fields


def _path(value: str | None) -> str | None:
    """Return a base path to append to the address, or ``None`` for a hostile one."""
    if value is None or value in ("", "/"):
        return ""
    path = f"/{value.strip('/')}"
    segments = path.split("/")[1:]
    if (
        len(path) > _MAX_PATH
        or not _PATH_CHARACTERS.issuperset(path)
        or any(segment in ("", ".", "..") for segment in segments)
    ):
        return None
    return path


def _program(name: str, announced: ProviderId) -> ProviderId:
    """PrusaLink on a Raspberry Pi also calls itself an OctoPrint, for old slicers."""
    if announced is ProviderId.OCTOPRINT and name.startswith(_PRUSALINK_NAME):
        return ProviderId.PRUSALINK
    return announced


def _service(host: str, name: str, instance: _Instance) -> PrinterSighting | None:
    if instance.port is None or instance.text is None or instance.port == 0:
        return None
    if instance.provider is ProviderId.PRUSALINK and is_prusa_connect(instance.text):
        return None
    octoprint = instance.provider is ProviderId.OCTOPRINT
    moonraker = instance.provider is ProviderId.MOONRAKER
    path = _path(instance.text.get("route_prefix" if moonraker else "path"))
    if path is None:
        return None
    return PrinterSighting(
        provider_id=_program(name, instance.provider),
        method=DiscoveryMethod.MDNS,
        identity=f"{host}:{instance.port}{path}",
        host=host,
        port=instance.port,
        address=http_address(host, instance.port, path),
        name=label(name.partition("._")[0]),
        model=label(instance.text.get("model")) if octoprint else None,
    )


def _question(names: Iterable[tuple[str, int]]) -> list[bytes]:
    outgoing = DNSOutgoing(_QUERY)
    for name, kind in names:
        outgoing.add_question(DNSQuestion(name, kind, _IN))
    return outgoing.packets()


def multicast_through(opened: socket.socket, interface: str) -> None:
    opened.setsockopt(
        socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(interface)
    )
    opened.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, _MULTICAST_TTL)


@asynccontextmanager
async def _askers(
    interfaces: Sequence[str], receive: Receive
) -> AsyncGenerator[list[asyncio.DatagramTransport]]:
    """One socket per interface: a multicast packet leaves through a single one."""
    async with AsyncExitStack() as stack:
        transports: list[asyncio.DatagramTransport] = []
        for interface in interfaces:
            opened = udp_socket(address=interface)
            multicast_through(opened, interface)
            transports.append(
                await stack.enter_async_context(datagrams(opened, receive))
            )
        yield transports


async def browse_mdns(
    report: Report,
    *,
    seconds: float,
    interfaces: Sequence[str],
    group: tuple[str, int] = MDNS_GROUP,
) -> None:
    """Ask three times during the window and report every complete service."""
    answers = ServiceAnswers()

    def receive(data: bytes, source: str) -> None:
        for sighting in answers.read(data, source):
            report(sighting)

    async with _askers(interfaces, receive) as transports:
        elapsed = 0.0
        for moment in _ASK_AT:
            if moment > seconds:
                break
            await asyncio.sleep(moment - elapsed)
            elapsed = moment
            wanted = [(name, _PTR) for name in _SERVICES]
            for name in answers.unanswered():
                wanted += [(name, _SRV), (name, _TXT)]
            for questions in packets_of(wanted):
                for packet in _question(questions):
                    for transport in transports:
                        transport.sendto(packet, group)
        await asyncio.sleep(seconds - elapsed)
