"""The only address ranges a probe may touch."""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Iterator
from enum import StrEnum

MIN_PREFIX = 24
_PRIVATE = tuple(
    ipaddress.IPv4Network(block)
    for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


class RangeProblem(StrEnum):
    """Why a range cannot be searched."""

    INVALID = "discovery_range_invalid"
    NOT_PRIVATE = "discovery_range_not_private"
    TOO_LARGE = "discovery_range_too_large"


class LanRangeError(ValueError):
    """A range the probe refuses; ``problem`` is stable."""

    def __init__(self, problem: RangeProblem) -> None:
        super().__init__(problem.value)
        self.problem = problem


def is_private_host(host: str) -> bool:
    """Whether ``host`` is an IPv4 literal inside an RFC 1918 block."""
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return any(address in block for block in _PRIVATE)


def parse_lan_range(value: str) -> ipaddress.IPv4Network:
    """Read a CIDR range, refusing anything but a private IPv4 /24 or smaller."""
    try:
        network = ipaddress.IPv4Network(value.strip(), strict=False)
    except ValueError as exc:
        raise LanRangeError(RangeProblem.INVALID) from exc
    if not any(network.subnet_of(block) for block in _PRIVATE):
        raise LanRangeError(RangeProblem.NOT_PRIVATE)
    if network.prefixlen < MIN_PREFIX:
        raise LanRangeError(RangeProblem.TOO_LARGE)
    return network


def range_around(host: str) -> ipaddress.IPv4Network:
    """Return the /24 that contains a private address."""
    return parse_lan_range(f"{host}/{MIN_PREFIX}")


def range_hosts(
    networks: Iterable[ipaddress.IPv4Network], *, skip: frozenset[str] = frozenset()
) -> Iterator[str]:
    """Yield every host once, revalidating each range before it is expanded."""
    seen = set(skip)
    for network in networks:
        for address in parse_lan_range(str(network)).hosts():
            host = str(address)
            if host not in seen:
                seen.add(host)
                yield host
