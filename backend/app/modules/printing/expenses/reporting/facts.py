"""Report facts keep distinct clocks and monetary bases through CSV and aggregation."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from app.db.models.attempt_receipts import ReceiptState
from app.db.models.energy import EnergyProvider, Quantity
from app.db.models.types import AttemptOutcome
from app.modules.printing.energy.attribution import Source
from app.schemas.cost_reports import AttemptReference, LedgerKind


def micro(value: int) -> Decimal:
    return Decimal(f"{value}e-6")


def known_sum(values: Iterable[Decimal | None]) -> Decimal | None:
    known = [value for value in values if value is not None]
    return sum(known, Decimal(0)) if known else None


@dataclass(frozen=True, slots=True)
class Energy:
    kwh: Decimal | None = None
    source: Source | None = None
    estimated: bool = False
    requires_review: bool = False
    possible_seconds: Decimal | None = None
    counter_seconds: Decimal | None = None
    power_seconds: Decimal | None = None
    tariff_version: int | None = None


@dataclass(frozen=True, slots=True)
class Attempt:
    ref: AttemptReference
    printer_id: int | None
    state: AttemptOutcome
    started_at: datetime | None
    finished_at: datetime
    currency: str | None
    receipt_state: ReceiptState | None
    known_cost: Decimal | None
    complete_cost: Decimal | None
    material_cost: Decimal | None
    estimated_cost: bool
    missing: tuple[str, ...]
    energy: Energy


@dataclass(frozen=True, slots=True, kw_only=True)
class Entry:
    kind: LedgerKind
    owner_id: int
    revision: int | None
    line_id: int
    effective_at: datetime
    currency: str
    category: str
    technical_amount: Decimal | None
    posted_amount: Decimal | None = None
    currency_exponent: int | None = None
    state: str
    source: Literal["receipt", "catalog", "manual", "pending"] = "receipt"
    estimated: bool = False
    receipt_id: int | None = None
    issued_version: int | None = None
    source_line_id: int | None = None
    calculation_version: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Position:
    kind: Literal["delivery", "credit", "return"]
    shipment_id: int
    revision: int
    issued_version: int
    allocation_version: int
    effective_at: datetime
    currency: str
    currency_exponent: int
    line_id: int | None
    entry_line_id: int | None
    category: str | None
    lot_id: int
    lot_version: int
    start: int
    end: int
    minor_units_per_position: int | None
    restocked: bool | None = None

    @property
    def posted_amount(self) -> Decimal | None:
        if self.minor_units_per_position is None:
            return None
        total = (self.end - self.start) * self.minor_units_per_position
        return Decimal(f"{total}e-{self.currency_exponent}")


@dataclass(frozen=True, slots=True)
class Reading:
    reading_id: int
    binding_id: int
    printer_id: int | None
    source: EnergyProvider
    quantity: Quantity
    observed_at: datetime
    received_at: datetime
    epoch: int
    value: int
    unit: Literal["mW", "mWh"]
    origin_unit: str
    resolution: int
    verified_time: bool
