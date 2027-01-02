"""Versioned input and review receipts for manufacturing lots."""

from typing import Annotated, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    model_validator,
)

from app.db.models.cost_lots import LotState
from app.db.models.types import PrintJobState
from app.modules.printing.expenses.allocation import AllocationMethod
from app.modules.printing.expenses.money import INT64_MAX
from app.schemas.expenses import CurrencyCode, ExpenseLine, Label, RowId

PreviewHash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]

Quantity = Annotated[int, Field(strict=True, ge=0, lt=INT64_MAX)]
Version = Annotated[int, Field(strict=True, gt=0, le=2**31 - 1)]
AttemptIds = Annotated[tuple[RowId, ...], Field(max_length=500)]
ExpenseLines = Annotated[tuple[ExpenseLine, ...], Field(max_length=100)]


class LotDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    reference: Label
    currency: CurrencyCode
    attempt_ids: AttemptIds
    lot_lines: ExpenseLines = ()
    piece_lines: ExpenseLines = ()
    build_id: RowId | None = None

    @model_validator(mode="after")
    def unique_attempts(self) -> Self:
        if len(set(self.attempt_ids)) != len(self.attempt_ids):
            raise ValueError("Each physical attempt may be selected once")
        return self


class LotVersion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Version


class LotPatch(LotVersion):
    reference: Label | None = None
    currency: CurrencyCode | None = None
    attempt_ids: AttemptIds | None = None
    lot_lines: ExpenseLines | None = None
    piece_lines: ExpenseLines | None = None
    build_id: RowId | None = None

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        fields = self.model_fields_set - {"version"}
        if not fields or any(
            getattr(self, field) is None for field in fields - {"build_id"}
        ):
            raise ValueError("Provide at least one change; only build_id accepts null")
        return self


class LotReviewCommand(LotVersion):
    preview_hash: PreviewHash


class LotOutputConfirm(LotReviewCommand):
    produced_units: Quantity
    accepted_units: Quantity

    @model_validator(mode="after")
    def accepted_within_produced(self) -> Self:
        if self.accepted_units > self.produced_units:
            raise ValueError("Accepted units must not exceed produced units")
        return self


class LotClose(LotReviewCommand):
    accept_estimates: bool = Field(default=False, strict=True)


class LotAttemptEvidence(BaseModel):
    attempt_id: int
    historical_job_id: int
    ordinal: int
    model_id: int
    file_id: int
    printer_id: int | None
    plate_index: int | None
    state: PrintJobState
    outcome_unknown: bool = False
    started_at: AwareDatetime | None
    finished_at: AwareDatetime | None


class LotComponentAttempt(BaseModel):
    id: int
    historical_job_id: int
    planned_units: int
    physical_attempt_id: int | None
    version: int
    valid_units: int | None
    confirmed_at: AwareDatetime | None


class LotComponent(BaseModel):
    id: int
    name: str
    units_per_object: int
    valid_units: int
    attempts: tuple[LotComponentAttempt, ...]


class LotAssembly(BaseModel):
    build_id: int
    version: int
    requested_units: int
    max_complete_units: int
    components: tuple[LotComponent, ...]


class LotOutputEvidence(BaseModel):
    attempts: tuple[LotAttemptEvidence, ...]
    assembly: LotAssembly | None
    blockers: tuple[str, ...]


class LotConfirmedOutput(BaseModel):
    produced_units: Quantity
    accepted_units: Quantity
    rejected_units: Quantity
    confirmed_by: int
    confirmed_at: AwareDatetime
    evidence: LotOutputEvidence


class LotAttemptCharge(BaseModel):
    attempt_id: int
    version: int
    currency: str | None
    total: str | None
    estimated: bool
    missing: tuple[str, ...]
    breakdown: dict[str, JsonValue]


class LotExpenseRead(BaseModel):
    line: ExpenseLine
    amount: str | None


class LotPositionShare(BaseModel):
    start: int
    end: int
    minor_units_per_position: str


class LotReviewData(BaseModel):
    id: int
    version: int
    reference: str
    currency: str
    currency_exponent: int
    calculation_version: int
    allocation_version: int
    allocation_method: AllocationMethod
    evidence: LotOutputEvidence
    output_confirmed: bool
    produced_units: int | None
    accepted_units: int | None
    rejected_units: int | None
    attempts: tuple[LotAttemptCharge, ...]
    lot_lines: tuple[LotExpenseRead, ...]
    piece_lines: tuple[LotExpenseRead, ...]
    missing: tuple[str, ...]
    known_subtotal: str | None
    total: str | None
    estimated: bool
    loss: bool
    cost_per_unit: str | None
    positions: tuple[LotPositionShare, ...]
    posted_minor_units: str | None
    rounding_adjustment: str | None


class LotPreview(LotReviewData):
    preview_hash: PreviewHash


class LotReceipt(LotPreview):
    closed_by: int
    closed_at: AwareDatetime
    accepted_estimates: bool


class LotSummary(BaseModel):
    id: int
    reference: str
    currency: str
    accepted_units: int
    state: LotState
    version: int
    total: str | None
    cost_per_unit: str | None = Field(
        default=None, description="Closed lot total per accepted piece."
    )
    available_units: int | None = Field(
        default=None,
        description="Accepted pieces of a closed lot not reserved, shipped or "
        "returned unusable.",
    )
    build_id: int | None
    closed_at: AwareDatetime | None
    created_at: AwareDatetime


class LotAttemptLabel(BaseModel):
    """Current display names for a lot attempt, outside the frozen receipt."""

    attempt_id: int
    # None for a print started outside PrintStash, or a removed printer.
    model_name: str | None
    printer_name: str | None
    file_name: str


class LotRead(LotSummary):
    attempt_ids: tuple[int, ...]
    lot_lines: tuple[ExpenseLine, ...]
    piece_lines: tuple[ExpenseLine, ...]
    confirmation: LotConfirmedOutput | None
    receipt: LotReceipt | None
    # Idempotent replays return stored reads from before labels existed.
    attempt_labels: tuple[LotAttemptLabel, ...] = ()


class LotPage(BaseModel):
    items: list[LotSummary]
    next_cursor: int | None


class LotCandidate(BaseModel):
    id: int
    historical_job_id: int
    ordinal: int
    model_id: int
    model_name: str | None
    remote_filename: str
    printer_id: int | None
    printer_name: str | None
    state: PrintJobState
    outcome_unknown: bool = False
    finished_at: AwareDatetime | None
    build_id: int | None


class CandidatePage(BaseModel):
    items: list[LotCandidate]
    next_cursor: int | None
