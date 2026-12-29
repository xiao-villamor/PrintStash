"""A network with chosen printers on it, for searches that must not touch a real one."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from ipaddress import IPv4Address, IPv4Network

from printstash_core.printers import ProviderId
from printstash_core.printers.discovery import (
    DiscoveryMethod,
    PrinterSighting,
    Report,
)
from printstash_core.printers.discovery.interfaces import NetworkMode


def sighting(
    host: str = "192.168.1.40",
    *,
    provider: ProviderId = ProviderId.MOONRAKER,
    method: DiscoveryMethod = DiscoveryMethod.NETWORK_PROBE,
    port: int = 7125,
    serial: str | None = None,
    **fields: str,
) -> PrinterSighting:
    """What a detector says about one machine."""
    seen = PrinterSighting(
        provider_id=provider,
        method=method,
        identity=f"{host}:{port}" if serial is None else serial,
        host=host,
        port=port,
        address=f"http://{host}:{port}" if serial is None else host,
        serial=serial,
    )
    return replace(seen, **fields)


@dataclass
class FakeNetwork:
    """``answers`` are heard by the detector each one names."""

    answers: list[PrinterSighting] = field(default_factory=list)
    kind: NetworkMode = NetworkMode.LOCAL
    own: str | None = None
    attached: tuple[str, ...] = ()
    broken: frozenset[DiscoveryMethod] = frozenset()
    probed: list[str] = field(default_factory=list)
    ran: list[DiscoveryMethod] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)
    asked: list[str] = field(default_factory=list)

    def mode(self) -> NetworkMode:
        return self.kind

    def own_range(self) -> IPv4Network | None:
        return None if self.own is None else IPv4Network(self.own)

    def owns(self, host: str) -> bool:
        return any(IPv4Address(host) in IPv4Network(net) for net in self.attached)

    def find_host(self, name: str) -> str | None:
        self.asked.append(name)
        return self.names.get(name)

    def _hear(self, method: DiscoveryMethod, report: Report) -> None:
        self.ran.append(method)
        if method in self.broken:
            raise PermissionError("socket refused")
        for answer in self.answers:
            if answer.method is method and (
                method is not DiscoveryMethod.NETWORK_PROBE
                or answer.host in self.probed
            ):
                report(answer)

    async def hear_bambu(self, report: Report) -> None:
        self._hear(DiscoveryMethod.BAMBU_ANNOUNCEMENTS, report)

    async def browse_mdns(self, report: Report) -> None:
        self._hear(DiscoveryMethod.MDNS, report)

    async def call_elegoo(self, report: Report) -> None:
        self._hear(DiscoveryMethod.ELEGOO_BROADCAST, report)

    async def probe(self, hosts: Iterable[str], report: Report) -> None:
        self.probed = list(hosts)
        self._hear(DiscoveryMethod.NETWORK_PROBE, report)
