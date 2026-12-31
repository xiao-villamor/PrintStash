"""Run every detector this installation can use, side by side."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from ipaddress import IPv4Address, IPv4Network

from printstash_core.printers.discovery import (
    DiscoveryMethod,
    PrinterSighting,
    Report,
    is_private_host,
    range_hosts,
)
from printstash_core.printers.discovery.interfaces import NetworkMode

from app.core.logging import get_logger
from app.db.models.printer_discovery import DetectorOutcome, DetectorReason

from .network import DiscoveryNetwork

logger = get_logger(__name__)

MAX_SIGHTINGS = 256
MAX_PER_HOST = 8


@dataclass(frozen=True)
class ProbePlan:
    """The ranges to ask, without the machines already known."""

    ranges: tuple[IPv4Network, ...]
    skip: frozenset[str]

    def covers(self, host: str) -> bool:
        return host not in self.skip and any(
            IPv4Address(host) in network for network in self.ranges
        )


@dataclass(frozen=True)
class SearchPlan:
    """What one search covers. ``probe`` is ``None`` when it asks no address."""

    listen: bool
    probe: ProbePlan | None


@dataclass(frozen=True)
class DetectorResult:
    method: DiscoveryMethod
    outcome: DetectorOutcome
    reason: DetectorReason | None = None


@dataclass
class Sightings:
    """Sightings handed from the network loop to the Job's thread, bounded.

    Whoever is on the network chooses what arrives here, so one machine may claim a
    few printers and a search accepts a few hundred. A printer found by its address is
    taken again when it then announces its name.
    """

    _waiting: list[PrinterSighting] = field(default_factory=list)
    _seen: dict[tuple[str, str], PrinterSighting] = field(default_factory=dict)
    _per_host: dict[str, int] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def report(self, sighting: PrinterSighting) -> None:
        key = (sighting.provider_id.value, sighting.identity)
        with self._lock:
            first = self._seen.get(key)
            if first is not None:
                if first.name is None and sighting.name is not None:
                    self._seen[key] = named = replace(
                        sighting,
                        model=sighting.model or first.model,
                        variant=sighting.variant or first.variant,
                    )
                    self._waiting.append(named)
                return
            from_host = self._per_host.get(sighting.host, 0)
            if (
                not is_private_host(sighting.host)
                or len(self._seen) >= MAX_SIGHTINGS
                or from_host >= MAX_PER_HOST
            ):
                return
            self._seen[key] = sighting
            self._per_host[sighting.host] = from_host + 1
            self._waiting.append(sighting)

    def take(self) -> list[PrinterSighting]:
        """Return what arrived since the last call."""
        with self._lock:
            waiting, self._waiting = self._waiting, []
        return waiting

    def seen(self) -> frozenset[tuple[str, str]]:
        with self._lock:
            return frozenset(self._seen)


async def _run(
    method: DiscoveryMethod,
    detector: Callable[[Report], Awaitable[None]],
    report: Report,
) -> DetectorResult:
    try:
        await detector(report)
    except OSError:
        logger.warning("printer detector failed", extra={"method": method.value})
        return DetectorResult(
            method, DetectorOutcome.FAILED, DetectorReason.SOCKET_UNAVAILABLE
        )
    return DetectorResult(method, DetectorOutcome.RAN)


async def search(
    plan: SearchPlan, network: DiscoveryNetwork, report: Report
) -> list[DetectorResult]:
    """Run the planned detectors and say how each one went."""
    running: list[Awaitable[DetectorResult]] = []
    skipped: list[DetectorResult] = []
    listeners = (
        (DiscoveryMethod.BAMBU_ANNOUNCEMENTS, network.hear_bambu),
        (DiscoveryMethod.MDNS, network.browse_mdns),
        (DiscoveryMethod.ELEGOO_BROADCAST, network.call_elegoo),
    )
    bridged = plan.listen and network.mode() is not NetworkMode.LOCAL
    for method, detector in listeners if plan.listen else ():
        if bridged:
            skipped.append(
                DetectorResult(
                    method, DetectorOutcome.UNAVAILABLE, DetectorReason.BRIDGE_NETWORK
                )
            )
        else:
            running.append(_run(method, detector, report))

    if plan.probe is not None:
        if plan.probe.ranges:
            targets = range_hosts(plan.probe.ranges, skip=plan.probe.skip)

            async def probe(report: Report) -> None:
                await network.probe(targets, report)

            running.append(_run(DiscoveryMethod.NETWORK_PROBE, probe, report))
        else:
            skipped.append(
                DetectorResult(
                    DiscoveryMethod.NETWORK_PROBE,
                    DetectorOutcome.UNAVAILABLE,
                    DetectorReason.NO_RANGE,
                )
            )
    return [*skipped, *await asyncio.gather(*running)]
