"""Ask the local network for OctoPrint and Moonraker by multicast DNS.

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
    DNSAddress,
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

MDNS_GROUP = ("224.0.0.251", 5353)
_QUERY, _IN = 0x0000, 1
_A, _PTR, _TXT, _SRV = 1, 12, 16, 33
_MULTICAST_TTL = 255
_ASK_AT = (0.0, 1.0, 2.0)
_MAX_INSTANCES = 256
_SERVICES = MappingProxyType(
    {
        "_octoprint._tcp.local.": ProviderId.OCTOPRINT,
        "_moonraker._tcp.local.": ProviderId.MOONRAKER,
    }
)
_PATH_CHARACTERS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/"
)
_MAX_PATH = 200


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
        """Name the services announced without the rest of their description."""
        return [
            name
            for (_, name), instance in self._instances.items()
            if instance.port is None or instance.text is None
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


def _service(host: str, name: str, instance: _Instance) -> PrinterSighting | None:
    if instance.port is None or instance.text is None or instance.port == 0:
        return None
    octoprint = instance.provider is ProviderId.OCTOPRINT
    path = _path(instance.text.get("path" if octoprint else "route_prefix"))
    if path is None:
        return None
    return PrinterSighting(
        provider_id=instance.provider,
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


@asynccontextmanager
async def _askers(
    interfaces: Sequence[str], receive: Receive
) -> AsyncGenerator[list[asyncio.DatagramTransport]]:
    """One socket per interface: a multicast packet leaves through a single one."""
    async with AsyncExitStack() as stack:
        transports: list[asyncio.DatagramTransport] = []
        for interface in interfaces:
            opened = udp_socket(address=interface)
            opened.setsockopt(
                socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(interface)
            )
            opened.setsockopt(
                socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, _MULTICAST_TTL
            )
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
            for packet in _question(wanted):
                for transport in transports:
                    transport.sendto(packet, group)
        await asyncio.sleep(seconds - elapsed)


async def resolve_local_name(
    hostname: str,
    *,
    seconds: float,
    interfaces: Sequence[str],
    group: tuple[str, int] = MDNS_GROUP,
) -> str | None:
    """Return the IPv4 address a ``.local`` name answers with, or ``None``."""
    wanted = f"{hostname.lower().rstrip('.')}."
    answered: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    def receive(data: bytes, _source: str) -> None:
        incoming = DNSIncoming(data)
        if not incoming.valid or not incoming.is_response():
            return
        for record in incoming.answers():
            if (
                isinstance(record, DNSAddress)
                and record.type == _A
                and record.name.lower() == wanted
                and not answered.done()
            ):
                answered.set_result(socket.inet_ntoa(record.address))

    async with _askers(interfaces, receive) as transports:
        for packet in _question([(wanted, _A)]):
            for transport in transports:
                transport.sendto(packet, group)
        try:
            async with asyncio.timeout(seconds):
                return await answered
        except TimeoutError:
            return None
