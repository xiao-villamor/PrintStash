"""What the administrator decided about searching the network."""

from __future__ import annotations

from ipaddress import IPv4Network

from printstash_core.printers.discovery import parse_lan_range
from printstash_core.printers.discovery.interfaces import NetworkMode
from sqlmodel import Session, col, delete, select

from app.core.time import utcnow
from app.db.models import (
    DiscoveryCadence,
    DiscoveryRange,
    DiscoverySettings,
    ProbeMode,
)
from app.db.models.printer_discovery import MAX_DISCOVERY_RANGES
from app.db.setup_state import is_configured
from app.schemas.printer_discovery import DiscoverySettingsUpdate

from . import network

_CRON = {
    DiscoveryCadence.HOURLY: "7 * * * *",
    DiscoveryCadence.SIX_HOURS: "7 */6 * * *",
    DiscoveryCadence.DAILY: "7 4 * * *",
}


class RangesFull(ValueError):
    """Every slot for a remembered range is taken."""


def read(session: Session) -> DiscoverySettings:
    """The stored choices, or the defaults of an installation that made none."""
    stored = session.get(DiscoverySettings, 1)
    return DiscoverySettings() if stored is None else stored


def ranges(session: Session) -> tuple[IPv4Network, ...]:
    """Ranges the administrator allowed, oldest first."""
    rows = session.exec(
        select(DiscoveryRange)
        .order_by(col(DiscoveryRange.created_at), col(DiscoveryRange.cidr))
        .limit(MAX_DISCOVERY_RANGES)
    ).all()
    return tuple(parse_lan_range(row.cidr) for row in rows)


def remember_range(session: Session, asked: IPv4Network) -> None:
    """Allow one more range. Allowing it again changes nothing."""
    known = ranges(session)
    if asked in known:
        return
    if len(known) >= MAX_DISCOVERY_RANGES:
        raise RangesFull
    session.add(DiscoveryRange(cidr=str(asked), created_at=utcnow()))


def update(session: Session, body: DiscoverySettingsUpdate) -> None:
    """Replace every choice. ``LanRangeError`` names a range that is refused."""
    wanted = {str(parse_lan_range(value)) for value in body.ranges}
    stored = session.get(DiscoverySettings, 1)
    if stored is None:
        stored = DiscoverySettings()
    stored.background_enabled = body.background_enabled
    stored.cadence = body.cadence
    stored.probe_mode = body.probe_mode
    session.add(stored)
    known = {str(allowed) for allowed in ranges(session)}
    if known - wanted:
        session.exec(
            delete(DiscoveryRange).where(col(DiscoveryRange.cidr).in_(known - wanted))
        )
    now = utcnow()
    session.add_all(
        DiscoveryRange(cidr=cidr, created_at=now) for cidr in sorted(wanted - known)
    )


def schedule(session: Session) -> str | None:
    """When to search by itself, or ``None`` while that is off."""
    chosen = read(session)
    if (
        not chosen.background_enabled
        or network.current().mode() is NetworkMode.OFF
        or not is_configured(session)
    ):
        return None
    return _CRON[chosen.cadence]


def may_probe(session: Session, *, requested: bool) -> bool:
    """Whether a search may ask every address of a range."""
    mode = read(session).probe_mode
    return mode is ProbeMode.BACKGROUND or (requested and mode is ProbeMode.ON_DEMAND)
