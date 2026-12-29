"""The printer discovery API: what was found, how, and what may be searched."""

from __future__ import annotations

from printstash_core.printers.discovery import DiscoveryMethod
from printstash_core.printers.discovery.interfaces import NetworkMode
from pydantic import BaseModel, ConfigDict, Field

from app.db.models import (
    DetectorOutcome,
    DetectorReason,
    DiscoveryCadence,
    PrinterProvider,
    ProbeMode,
)
from app.db.models.printer_discovery import MAX_DISCOVERY_RANGES
from app.schemas.instants import StoredUtcInstant


class DiscoveredPrinterRead(BaseModel):
    id: int
    provider: PrinterProvider
    variant: str | None
    method: DiscoveryMethod
    host: str
    address: str
    name: str | None
    model: str | None
    serial: str | None
    first_seen_at: StoredUtcInstant
    last_seen_at: StoredUtcInstant
    dismissed: bool


class DetectorRead(BaseModel):
    method: DiscoveryMethod
    outcome: DetectorOutcome
    reason: DetectorReason | None
    finished_at: StoredUtcInstant


class DiscoverySettingsRead(BaseModel):
    background_enabled: bool
    cadence: DiscoveryCadence
    probe_mode: ProbeMode
    ranges: list[str]


class DiscoverySettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    background_enabled: bool
    cadence: DiscoveryCadence
    probe_mode: ProbeMode
    ranges: list[str] = Field(max_length=MAX_DISCOVERY_RANGES)


class DiscoveryRead(BaseModel):
    """Everything the panel shows. ``active_job_id`` is the search under way."""

    network_mode: NetworkMode
    own_range: str | None = Field(
        description="The range PrintStash searches without being told one."
    )
    suggested_range: str | None = Field(
        description="The caller's own range, offered while none is known."
    )
    settings: DiscoverySettingsRead
    detectors: list[DetectorRead]
    active_job_id: str | None
    printers: list[DiscoveredPrinterRead]


class DiscoveryScanCreate(BaseModel):
    """Listen, and ask every address of the known ranges unless ``listen_only``."""

    model_config = ConfigDict(extra="forbid")

    listen_only: bool = False
    range: str | None = Field(
        default=None,
        max_length=18,
        description="Search only this private range, and remember it.",
    )


class DiscoveredPrinterUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dismissed: bool


class DiscoveryScanAccepted(BaseModel):
    job_id: str
