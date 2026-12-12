"""Inputs and decisions shared by reservation callers."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from app.db.models import JobPriority, StockReason
from app.modules.printing.print_spools import PlannedSpool


@dataclass(frozen=True)
class StockActor:
    user_id: int
    auth_version: int


@dataclass(frozen=True)
class StockCandidate:
    file_id: int
    plate_index: int | None
    plan: tuple[PlannedSpool, ...]
    selection_target: str
    printer_id: int | None = None
    printer_name: str | None = None
    job_id: int | None = None
    priority: JobPriority = JobPriority.NORMAL
    feed_slots: Mapping[int, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ObservedSpool:
    spool_id: int
    filament_id: int | None
    material: str | None
    color_hex: str | None
    name: str | None
    location: str | None
    observed_g: Decimal | None


@dataclass(frozen=True)
class StockObservation:
    selection_target: str
    actor: StockActor
    settings_version: int
    ticket: int
    observed_at: datetime | None
    fresh_until: datetime | None
    spools: dict[int, ObservedSpool]
    digest: str | None = None

    @property
    def available(self) -> bool:
        return self.observed_at is not None


@dataclass(frozen=True)
class StockBalance:
    selection_target: str
    spool_id: int
    observed_g: Decimal | None
    reserved_g: Decimal
    margin_g: Decimal
    free_g: Decimal | None


@dataclass(frozen=True)
class StockShortage:
    balance: StockBalance
    required_g: Decimal
    missing_g: Decimal


@dataclass(frozen=True)
class StockAlternative:
    selection_target: str
    spool_id: int
    filament_id: int
    material: str
    color_hex: str | None
    name: str | None
    location: str
    balance: StockBalance


@dataclass(frozen=True)
class StockDecision:
    reason: StockReason | None
    balances: tuple[StockBalance, ...] = ()
    shortages: tuple[StockShortage, ...] = ()
    alternatives: dict[int, tuple[StockAlternative, ...]] = field(default_factory=dict)
    required_g: dict[int, Decimal] = field(default_factory=dict)

    @property
    def granted(self) -> bool:
        return self.reason is None


@dataclass(frozen=True)
class StockMargin:
    grams: Decimal
    version: int


@dataclass(frozen=True)
class StockAccounting:
    attempt_id: int
    job_id: int | None
    printer_id: int | None
    plate_index: int | None
    selection_target: str
    spool_ids: tuple[int, ...]
    version: int
    receipt_id: int | None
    production_attempt_id: int | None = None
