"""Remember what a search found, and forget what left the network."""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from printstash_core.printers.discovery import DiscoveryMethod, PrinterSighting
from sqlalchemy import func
from sqlmodel import Session, col, select

from app.core.time import ensure_utc
from app.db.models import (
    DetectorOutcome,
    DiscoveredPrinter,
    DiscoveryDetector,
    Printer,
    PrinterProvider,
)
from app.db.scopes import live
from app.modules.printing.printer_address import printer_hostname, printer_port

from .search import DetectorResult, SearchPlan

MAX_REMEMBERED = 200
MISSED_SCANS_BEFORE_REMOVAL = 3
_FORGET_AFTER = timedelta(days=7)
_FORGET_DISMISSED_AFTER = timedelta(days=365)
_WEB_PORTS = frozenset({80, 443})

Key = tuple[str, str]


@dataclass(frozen=True)
class ConfiguredPrinters:
    """What identifies the printers PrintStash already has."""

    serials: frozenset[Key]
    endpoints: Mapping[str, frozenset[tuple[PrinterProvider, int | None]]]

    def hosts(self) -> frozenset[str]:
        return frozenset(self.endpoints)

    def includes(
        self, provider: PrinterProvider, serial: str | None, host: str, port: int
    ) -> bool:
        """Whether a sighting is one of them.

        The same address means the same machine, except for a second instance of one
        service on a port of its own, as on a computer that runs two OctoPrints.
        """
        if serial is not None and (provider.value, serial.upper()) in self.serials:
            return True
        known = self.endpoints.get(host)
        if known is None:
            return False
        return not all(
            other is provider
            and other_port is not None
            and other_port != port
            and _WEB_PORTS.isdisjoint((other_port, port))
            for other, other_port in known
        )


def configured_printers(
    session: Session, resolved: Mapping[str, str] | None = None
) -> ConfiguredPrinters:
    """Read the printers in use. ``resolved`` gives the address behind a name."""
    addresses = {} if resolved is None else resolved
    serials: set[Key] = set()
    endpoints: dict[str, set[tuple[PrinterProvider, int | None]]] = {}
    for printer in session.exec(select(Printer).where(live(Printer))):
        serials.update(
            (printer.provider.value, serial.upper())
            for serial in (printer.bambu_serial, printer.elegoo_centauri_mainboard_id)
            if serial is not None
        )
        name = _host_of(printer)
        if name is not None:
            endpoints.setdefault(addresses.get(name, name), set()).add(
                (printer.provider, printer_port(printer))
            )
    return ConfiguredPrinters(
        serials=frozenset(serials),
        endpoints={host: frozenset(uses) for host, uses in endpoints.items()},
    )


def configured_names(session: Session) -> list[str]:
    """Host names, not addresses, that printers in use are reached by."""
    hosts = {
        _host_of(printer)
        for printer in session.exec(select(Printer).where(live(Printer)))
    }
    return sorted(host for host in hosts if host is not None and not _is_address(host))


def _host_of(printer: Printer) -> str | None:
    """The configured host. A printer saved without a usable address occupies none."""
    try:
        printer_port(printer)
        return printer_hostname(printer)
    except ValueError:
        return None


def _is_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def provider_of(sighting: PrinterSighting) -> PrinterProvider:
    return PrinterProvider(sighting.provider_id.value)


def _key(row: DiscoveredPrinter) -> Key:
    return row.provider.value, row.identity


def record(
    session: Session, sightings: Iterable[PrinterSighting], *, now: datetime
) -> None:
    """Add or refresh one row per printer, up to the number worth showing."""
    found = {(item.provider_id.value, item.identity): item for item in sightings}
    if not found:
        return
    rows = {
        _key(row): row
        for row in session.exec(
            select(DiscoveredPrinter).where(
                col(DiscoveredPrinter.identity).in_({key[1] for key in found})
            )
        )
    }
    room = (
        MAX_REMEMBERED
        - session.exec(select(func.count(col(DiscoveredPrinter.id)))).one()
    )
    for key, item in found.items():
        row = rows.get(key)
        if row is None:
            if room <= 0:
                continue
            room -= 1
            row = DiscoveredPrinter(
                provider=provider_of(item),
                method=item.method,
                identity=item.identity,
                host=item.host,
                port=item.port,
                address=item.address,
                first_seen_at=now,
                last_seen_at=now,
            )
        row.method = item.method
        row.host = item.host
        row.port = item.port
        row.address = item.address
        row.variant = item.variant
        row.serial = item.serial
        row.name = item.name or row.name
        row.model = item.model
        row.last_seen_at = now
        row.missed_scans = 0
        session.add(row)


def settle(
    session: Session,
    results: Iterable[DetectorResult],
    *,
    plan: SearchPlan,
    seen: frozenset[Key],
    configured: ConfiguredPrinters,
    now: datetime,
) -> None:
    """Store how each detector went and drop what is gone or already added.

    A printer is missed only by the detector that found it: a search that asked one
    range says nothing about a printer that announces itself elsewhere.
    """
    results = list(results)
    for result in results:
        detector = session.get(DiscoveryDetector, result.method)
        if detector is None:
            detector = DiscoveryDetector(
                method=result.method, outcome=result.outcome, finished_at=now
            )
        detector.outcome = result.outcome
        detector.reason = result.reason
        detector.finished_at = now
        session.add(detector)

    ran = {item.method for item in results if item.outcome is DetectorOutcome.RAN}
    for row in session.exec(select(DiscoveredPrinter).limit(MAX_REMEMBERED)).all():
        if configured.includes(row.provider, row.serial, row.host, row.port):
            session.delete(row)
            continue
        if _key(row) not in seen and _was_looked_for(row, ran, plan):
            row.missed_scans += 1
            session.add(row)
        if _is_gone(row, now):
            session.delete(row)


def _was_looked_for(
    row: DiscoveredPrinter, ran: set[DiscoveryMethod], plan: SearchPlan
) -> bool:
    if row.method not in ran:
        return False
    if row.method is DiscoveryMethod.NETWORK_PROBE:
        return plan.probe is not None and plan.probe.covers(row.host)
    return True


def _is_gone(row: DiscoveredPrinter, now: datetime) -> bool:
    unseen = now - ensure_utc(row.last_seen_at)
    if row.dismissed_at is not None:
        return unseen > _FORGET_DISMISSED_AFTER
    return row.missed_scans >= MISSED_SCANS_BEFORE_REMOVAL or unseen > _FORGET_AFTER


def candidates(session: Session) -> list[DiscoveredPrinter]:
    """Printers that could be added, longest known first, hidden ones included."""
    configured = configured_printers(session)
    rows = session.exec(
        select(DiscoveredPrinter)
        .order_by(col(DiscoveredPrinter.first_seen_at), col(DiscoveredPrinter.id))
        .limit(MAX_REMEMBERED)
    )
    return [
        row
        for row in rows
        if not configured.includes(row.provider, row.serial, row.host, row.port)
    ]
