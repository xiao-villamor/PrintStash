"""The network this process can search, behind one seam."""

from __future__ import annotations

import os
from collections.abc import Iterable
from ipaddress import IPv4Network
from typing import Protocol

from printstash_core.printers.discovery import (
    DiscoveryMethod,
    Report,
    is_private_host,
    range_around,
)
from printstash_core.printers.discovery.interfaces import (
    LanInterface,
    NetworkMode,
    in_container,
    lan_interfaces,
    network_mode,
    primary_host,
)

from app.core.config import PrinterDiscoveryNetwork, settings

LISTEN_SECONDS = 16.0
_MDNS_SECONDS = 5.0
_BROADCAST_SECONDS = 3.0
_NAME_SECONDS = 1.5
_ALL_HOSTS = "255.255.255.255"


class DiscoveryNetwork(Protocol):
    """What a search needs from the network. ``OSError`` means a socket failed."""

    def mode(self) -> NetworkMode: ...

    def own_range(self) -> IPv4Network | None:
        """The range around this machine, when it sits on the home network."""
        ...

    def owns(self, host: str) -> bool:
        """Whether ``host`` belongs to a network this process is attached to."""
        ...

    def find_host(self, name: str) -> str | None:
        """The address of the machine that carries a ``.local`` name. Blocks briefly."""
        ...

    async def hear_bambu(self, report: Report) -> None: ...

    async def browse_mdns(self, report: Report) -> None: ...

    async def call_elegoo(self, report: Report) -> None: ...

    async def probe(self, hosts: Iterable[str], report: Report) -> None: ...


class SystemNetwork:
    """The interfaces of the machine or container PrintStash runs in."""

    def _interfaces(self) -> tuple[LanInterface, ...]:
        return lan_interfaces()

    def _hosts(self) -> list[str]:
        return [interface.host for interface in self._interfaces()]

    def mode(self) -> NetworkMode:
        chosen = settings.printer_discovery_network
        if chosen is not PrinterDiscoveryNetwork.AUTO:
            return NetworkMode(chosen.value)
        return network_mode(self._interfaces(), containerised=in_container(os.environ))

    def own_range(self) -> IPv4Network | None:
        if self.mode() is not NetworkMode.LOCAL:
            return None
        host = primary_host(self._interfaces())
        return None if host is None else range_around(host)

    def owns(self, host: str) -> bool:
        return is_private_host(host) and any(
            IPv4Network(f"{host}/32").subnet_of(interface.network.network)
            for interface in self._interfaces()
        )

    def find_host(self, name: str) -> str | None:
        from printstash_core.printers.discovery.host_names import find_host

        if self.mode() is not NetworkMode.LOCAL:
            return None
        try:
            return find_host(name, seconds=_NAME_SECONDS, interfaces=self._hosts())
        except OSError:
            return None

    async def hear_bambu(self, report: Report) -> None:
        from printstash_core.printers.discovery.bambu import listen_for_bambu

        await listen_for_bambu(report, seconds=LISTEN_SECONDS, interfaces=self._hosts())

    async def browse_mdns(self, report: Report) -> None:
        from printstash_core.printers.discovery.mdns import browse_mdns

        await browse_mdns(report, seconds=_MDNS_SECONDS, interfaces=self._hosts())

    async def call_elegoo(self, report: Report) -> None:
        from printstash_core.printers.discovery.elegoo import ask_elegoo

        await ask_elegoo(
            report,
            [_ALL_HOSTS],
            method=DiscoveryMethod.ELEGOO_BROADCAST,
            seconds=_BROADCAST_SECONDS,
            broadcast=True,
        )

    async def probe(self, hosts: Iterable[str], report: Report) -> None:
        from printstash_core.printers.discovery.elegoo import ask_elegoo
        from printstash_core.printers.discovery.probe import probe_hosts

        targets = list(hosts)
        await ask_elegoo(
            report,
            targets,
            method=DiscoveryMethod.NETWORK_PROBE,
            seconds=_BROADCAST_SECONDS,
        )
        await probe_hosts(targets, report)


_SYSTEM = SystemNetwork()
_bound: DiscoveryNetwork = _SYSTEM


def current() -> DiscoveryNetwork:
    """The network of this process."""
    return _bound


def bind(network: DiscoveryNetwork | None) -> None:
    """Search ``network`` instead, or this machine's own again with ``None``."""
    global _bound
    _bound = _SYSTEM if network is None else network
