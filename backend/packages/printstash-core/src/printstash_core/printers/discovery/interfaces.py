"""Which networks this machine is really on.

A container on a bridge has an address, but no announcement from the home network ever
reaches it. Telling the two apart is what lets a search say so instead of finding nothing.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import ifaddr

from .ranges import is_private_host

_SYS_NET = Path("/sys/class/net")
_CONTAINER_MARKERS = (Path("/.dockerenv"), Path("/run/.containerenv"))
_VIRTUAL_PREFIXES = (
    "br-",
    "cni",
    "docker",
    "flannel",
    "lxcbr",
    "podman",
    "tailscale",
    "tun",
    "veth",
    "virbr",
    "wg",
)
_LAN_DEVICE_TYPES = frozenset({"DEVTYPE=macvlan", "DEVTYPE=ipvlan"})
_DOCUMENTATION_HOST = ("192.0.2.1", 9)


class NetworkMode(StrEnum):
    """Whether announcements from the home network can arrive."""

    LOCAL = "local"
    BRIDGE = "bridge"
    OFF = "off"


@dataclass(frozen=True)
class LanInterface:
    """One private IPv4 address of this machine."""

    name: str
    network: ipaddress.IPv4Interface

    @property
    def host(self) -> str:
        return str(self.network.ip)


def lan_interfaces() -> tuple[LanInterface, ...]:
    """List this machine's private addresses, without container plumbing."""
    return tuple(
        LanInterface(
            adapter.nice_name, ipaddress.IPv4Interface(f"{ip.ip}/{ip.network_prefix}")
        )
        for adapter in ifaddr.get_adapters()
        if not adapter.nice_name.startswith(_VIRTUAL_PREFIXES)
        for ip in adapter.ips
        if isinstance(ip.ip, str) and is_private_host(ip.ip)
    )


def primary_host(interfaces: tuple[LanInterface, ...]) -> str | None:
    """Return the private address this machine reaches other networks from.

    Connecting a UDP socket only picks a route. Nothing is sent.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as opened:
        try:
            opened.connect(_DOCUMENTATION_HOST)
        except OSError:
            return None
        chosen = str(opened.getsockname()[0])
    return chosen if chosen in {interface.host for interface in interfaces} else None


def in_container(
    environment: Mapping[str, str], markers: tuple[Path, ...] = _CONTAINER_MARKERS
) -> bool:
    """Whether this process runs in Docker, Podman or Kubernetes."""
    return "KUBERNETES_SERVICE_HOST" in environment or any(
        marker.exists() for marker in markers
    )


def _is_container_end(name: str, sys_net: Path) -> bool:
    """Whether an interface is one end of a virtual cable into the host.

    Such an end names its peer as its link. A macvlan or ipvlan interface does too, but
    it sits on the home network and says so in its device type.
    """
    device = sys_net / name
    try:
        linked = (device / "iflink").read_text() != (device / "ifindex").read_text()
        kind = (device / "uevent").read_text().split()
    except OSError:
        return True
    return linked and _LAN_DEVICE_TYPES.isdisjoint(kind)


def network_mode(
    interfaces: tuple[LanInterface, ...],
    *,
    containerised: bool,
    sys_net: Path = _SYS_NET,
) -> NetworkMode:
    """Say whether any interface sits on the home network."""
    if containerised and all(
        _is_container_end(interface.name, sys_net) for interface in interfaces
    ):
        return NetworkMode.BRIDGE
    return NetworkMode.LOCAL
