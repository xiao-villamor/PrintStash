"""Private manufacturing inputs. Corrections can fill individual missing components."""

from datetime import datetime
from decimal import Decimal
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.db.models.attempt_receipts import ReceiptState
from app.db.models.types import PrintJobState
from app.modules.printing.energy.attribution import Source
from app.schemas.expenses import Amount, CurrencyCode, ExpenseLine


class ManualAmounts(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    currency: CurrencyCode | None = None
    material: Amount | None = None
    machine: Amount | None = None
    electricity: Amount | None = None


class EnergySummary(BaseModel):
    source: Source | None = None
    energy_mwh: int | None = None
    estimated: bool = False
    requires_review: bool = False
    counter_mwh: int | None = None
    power_mwh: int | None = None
    counter_coverage: float | None = None
    power_coverage: float | None = None
    alternatives: dict[str, int] = Field(default_factory=dict)
    diagnostics: list[str] = Field(default_factory=list)
    evidence: dict[str, object] = Field(default_factory=dict)
    tariff_version: int | None = None
    tariff_currency: str | None = None
    tariff_amount: Decimal | None = None


class AttemptRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    job_id: int
    ordinal: int
    printer_id: int | None
    state: PrintJobState
    started_at: datetime | None
    finished_at: datetime | None
    actual_duration_s: int | None
    elapsed_known: bool = Field(
        description="Whether finished_at - started_at is how long it printed."
    )
    plate_index: int | None

    @field_validator("elapsed_known", mode="before")
    @classmethod
    def unrecorded_is_unknown(cls, value: bool | None) -> bool:
        return value is True

    @model_validator(mode="after")
    def coincident_times_measure_nothing(self) -> Self:
        if self.started_at is None or self.finished_at is None:
            self.elapsed_known = False
        elif self.finished_at <= self.started_at:
            self.elapsed_known = False
        return self


class AttemptPage(BaseModel):
    items: list[AttemptRead]
    next_cursor: int | None


class EnergyRead(BaseModel):
    source: Source | None
    energy_mwh: int | None
    estimated: bool
    requires_review: bool
    counter_mwh: int | None
    power_mwh: int | None
    counter_coverage: float | None
    power_coverage: float | None
    alternatives: dict[str, int]
    diagnostics: list[str]


class ReceiptInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=0)
    preview_hash: str = Field(pattern="^[0-9a-f]{64}$")
    lines: list[ExpenseLine] | None = Field(default=None, max_length=200)
    manual: ManualAmounts | None = None
    energy_kwh: Amount | None = None
    energy_field: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    proposal_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    reason: str | None = Field(default=None, min_length=1, max_length=512)
    close: bool = False
    archive: bool = False
    accept_estimates: bool = False

    @model_validator(mode="after")
    def check(self) -> Self:
        if self.energy_field and self.energy_kwh is not None:
            raise ValueError("one_energy_source_required")
        if self.close and self.archive:
            raise ValueError("conflicting_states")
        if (
            self.manual is not None
            or self.energy_kwh is not None
            or self.energy_field
            or self.proposal_hash
            or self.archive
        ) and not (self.reason or "").strip():
            raise ValueError("reason_required")
        return self


class ProviderField(BaseModel):
    key: str
    provider: str
    name: str
    unit: str
    energy_mwh: int


class ReceiptRead(BaseModel):
    attempt_id: int
    version: int
    receipt_id: int | None = None
    previous_id: int | None = None
    state: ReceiptState
    currency: str | None
    total: str | None
    estimated: bool
    missing: list[str]
    breakdown: dict[str, object]
    energy: EnergySummary
    energy_fields: list[ProviderField] = Field(default_factory=list)
    manual: ManualAmounts
    lines: list[ExpenseLine]
    reason: str | None = None
    preview_hash: str
    created_at: datetime | None = None


class ReceiptPage(BaseModel):
    items: list[ReceiptRead]
    next_cursor: int | None
