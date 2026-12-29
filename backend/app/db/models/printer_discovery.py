"""Printers seen on the local network but not added, and how to look for them."""

from enum import StrEnum
from typing import ClassVar

from printstash_core.printers.discovery import DiscoveryMethod
from pydantic import NaiveDatetime
from sqlalchemy import CheckConstraint, Column, Index
from sqlmodel import Field

from app.db.enum_columns import EnumText, enum_check
from app.db.models.base import SQLModel
from app.db.models.types import PrinterProvider

MAX_DISCOVERY_RANGES = 4


class DiscoveryCadence(StrEnum):
    """How often PrintStash listens by itself."""

    HOURLY = "hourly"
    SIX_HOURS = "six_hours"
    DAILY = "daily"


class ProbeMode(StrEnum):
    """When PrintStash may ask every address of a range."""

    OFF = "off"
    ON_DEMAND = "on_demand"
    BACKGROUND = "background"


class DetectorOutcome(StrEnum):
    RAN = "ran"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"


class DetectorReason(StrEnum):
    """Why a detector could not run."""

    BRIDGE_NETWORK = "bridge_network"
    NO_RANGE = "no_range"
    SOCKET_UNAVAILABLE = "socket_unavailable"


class DiscoveredPrinter(SQLModel, table=True):
    """One printer that announced itself or answered the probe.

    ``identity`` is the machine's own serial number when it gives one and its
    address otherwise, so a printer that changes address stays one row.
    """

    __tablename__ = "discovered_printers"
    __audit_exclude__: ClassVar[bool] = True
    __table_args__ = (
        enum_check("provider", PrinterProvider),
        enum_check("method", DiscoveryMethod),
        CheckConstraint("port BETWEEN 1 AND 65535", name="port_range"),
        CheckConstraint("missed_scans >= 0", name="missed_scans_nonnegative"),
        CheckConstraint("last_seen_at >= first_seen_at", name="seen_in_order"),
        Index(
            "uq_discovered_printers_provider_identity",
            "provider",
            "identity",
            unique=True,
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    provider: PrinterProvider = Field(
        sa_column=Column(EnumText(PrinterProvider), nullable=False)
    )
    method: DiscoveryMethod = Field(
        sa_column=Column(EnumText(DiscoveryMethod), nullable=False)
    )
    identity: str = Field(max_length=255)
    host: str = Field(max_length=15)
    port: int
    address: str = Field(max_length=255)
    variant: str | None = Field(default=None, max_length=64)
    name: str | None = Field(default=None, max_length=120)
    model: str | None = Field(default=None, max_length=120)
    serial: str | None = Field(default=None, max_length=64)
    first_seen_at: NaiveDatetime
    last_seen_at: NaiveDatetime
    missed_scans: int = 0
    dismissed_at: NaiveDatetime | None = None


class DiscoverySettings(SQLModel, table=True):
    """The one row of choices about searching. Absent means the defaults here."""

    __tablename__ = "printer_discovery_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        enum_check("cadence", DiscoveryCadence),
        enum_check("probe_mode", ProbeMode),
    )

    id: int = Field(default=1, primary_key=True)
    background_enabled: bool = True
    cadence: DiscoveryCadence = Field(
        default=DiscoveryCadence.HOURLY,
        sa_column=Column(EnumText(DiscoveryCadence), nullable=False),
    )
    probe_mode: ProbeMode = Field(
        default=ProbeMode.ON_DEMAND,
        sa_column=Column(EnumText(ProbeMode), nullable=False),
    )


class DiscoveryRange(SQLModel, table=True):
    """A private range an administrator allowed PrintStash to search."""

    __tablename__ = "printer_discovery_ranges"

    cidr: str = Field(primary_key=True, max_length=18)
    created_at: NaiveDatetime


class DiscoveryDetector(SQLModel, table=True):
    """How the last search went for one way of finding printers."""

    __tablename__ = "printer_discovery_detectors"
    __audit_exclude__: ClassVar[bool] = True
    __table_args__ = (
        enum_check("method", DiscoveryMethod),
        enum_check("outcome", DetectorOutcome),
        enum_check("reason", DetectorReason),
        CheckConstraint("(outcome = 'ran') = (reason IS NULL)", name="reason_required"),
    )

    method: DiscoveryMethod = Field(
        sa_column=Column(EnumText(DiscoveryMethod), primary_key=True)
    )
    outcome: DetectorOutcome = Field(
        sa_column=Column(EnumText(DetectorOutcome), nullable=False)
    )
    reason: DetectorReason | None = Field(
        default=None, sa_column=Column(EnumText(DetectorReason), nullable=True)
    )
    finished_at: NaiveDatetime
