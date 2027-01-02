"""Administrative wire contract for Spoolman reservation review."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, model_validator

from app.core.config import settings
from app.db.models import FeedHoldReason, RoutingStrategy
from app.db.models.spool_consumption import SpoolConsumptionResolution
from app.modules.printing.print_spools import MAX_SPOOLS, PlannedSpool, SpoolSnapshot
from app.schemas.fleet import QueueJobCreate
from app.schemas.print_spools import (
    PlannedSpoolRead,
    PlannedSpoolWrite,
    SpoolSelectionTarget,
)


def _decimal_text(value: Decimal) -> str:
    text = str(value)
    if value.is_zero():
        return "0"
    if "." in text and "E" not in text:
        return text.rstrip("0").rstrip(".")
    return text


type Grams = Annotated[
    Decimal, PlainSerializer(_decimal_text, return_type=str, when_used="json")
]
type PositiveID = Annotated[int, Field(gt=0)]


class ReservationPreviewRequest(QueueJobCreate):
    mode: Literal["send", "queue"]
    quantity: int = Field(default=1, strict=True, gt=0)

    @model_validator(mode="after")
    def _mode_accepts_draft(self) -> "ReservationPreviewRequest":
        if self.mode == "send" and (
            self.strategy != RoutingStrategy.MANUAL or self.quantity != 1
        ):
            raise ValueError("reservation_send_requires_single_manual_destination")
        if self.quantity > settings.fleet_batch_max_quantity:
            raise ValueError("batch_quantity_exceeds_limit")
        return self


class ReservationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SaveMargin(ReservationRequest):
    margin_g: Decimal = Field(ge=0, le=1_000_000, allow_inf_nan=False, decimal_places=6)


class VerifiedReplacementSpool(PlannedSpoolWrite):
    spool_filament_id: int | None = Field(gt=0)


class ReselectHeldPlan(ReservationRequest):
    action: Literal["reselect"]
    spool_selection_target: SpoolSelectionTarget
    spool_plan: list[VerifiedReplacementSpool] = Field(
        min_length=1, max_length=MAX_SPOOLS
    )

    @model_validator(mode="after")
    def require_filament_identity(self) -> "ReselectHeldPlan":
        if not self.spool_selection_target.startswith("local-target-e") and any(
            entry.spool_filament_id is None for entry in self.spool_plan
        ):
            raise ValueError("spool_selection_unverified")
        return self

    def requested_plan(self) -> tuple[PlannedSpool, ...]:
        return tuple(
            PlannedSpool(
                tool_index=entry.tool_index,
                spool=SpoolSnapshot(entry.spool_id, None, entry.spool_filament_id),
            )
            for entry in self.spool_plan
        )


class ReleaseHeldPlan(ReservationRequest):
    action: Literal["release"]


type HeldPlanDecision = Annotated[
    ReselectHeldPlan | ReleaseHeldPlan, Field(discriminator="action")
]


class RollAccountingDecision(ReservationRequest):
    spool_id: PositiveID
    resolution: SpoolConsumptionResolution


class DeductRoll(ReservationRequest):
    spool_id: PositiveID
    resolution: Literal["deduct"]
    revision: PositiveID
    grams: Decimal = Field(gt=0, le=1_000_000, allow_inf_nan=False, decimal_places=3)


class ToolMeasurement(ReservationRequest):
    model_config = ConfigDict(strict=True, extra="forbid")
    tool_index: int = Field(ge=0)
    spool_id: PositiveID
    revision: PositiveID
    length_mm: float = Field(ge=0, le=1_000_000_000, allow_inf_nan=False)


class MeasuredTools(ReservationRequest):
    model_config = ConfigDict(strict=True, extra="forbid")
    production_attempt_id: PositiveID
    tools: list[ToolMeasurement] = Field(min_length=2, max_length=MAX_SPOOLS)


class AttemptAccountingDecision(ReservationRequest):
    spools: list[RollAccountingDecision | DeductRoll] = Field(
        min_length=1, max_length=MAX_SPOOLS
    )

    @model_validator(mode="after")
    def _unique_spools(self) -> "AttemptAccountingDecision":
        if len({item.spool_id for item in self.spools}) != len(self.spools):
            raise ValueError("reservation_duplicate_accounting_spool")
        return self


class ReservationState(StrEnum):
    FITS = "fits"
    SHORTAGE = "shortage"
    NEEDS_REVIEW = "needs_review"
    NO_PLAN = "no_plan"


class ObservationState(StrEnum):
    FRESH = "fresh"
    UNAVAILABLE = "unavailable"
    DISABLED = "disabled"
    NOT_REQUIRED = "not_required"


class ReservationReason(StrEnum):
    INSUFFICIENT_STOCK = "insufficient_stock"
    INVENTORY_UNAVAILABLE = "inventory_unavailable"
    INTEGRATION_DISABLED = "integration_disabled"
    SELECTION_CHANGED = "selection_changed"
    PLAN_UNVERIFIED = "plan_unverified"
    DEMAND_UNVERIFIED = "demand_unverified"
    SPOOL_UNAVAILABLE = "spool_unavailable"
    MATERIAL_CHANGED = "material_changed"
    FEED_CHANGED = "feed_changed"
    DESTINATION_UNRESOLVED = "destination_unresolved"
    OPERATOR_REVIEW = "operator_review"
    REQUESTER_ACCESS_REVOKED = "requester_access_revoked"
    ACCOUNTING_PENDING = "accounting_pending"


class ObservationRead(BaseModel):
    state: ObservationState
    observed_at: datetime | None
    fresh_until: datetime | None


class StockRead(BaseModel):
    spool_id: int
    filament_id: int | None
    name: str | None
    material: str | None
    color_hex: str | None
    location: str | None
    observed_g: Grams | None
    pending_g: Grams
    margin_g: Grams
    free_g: Grams | None


class ManualLoadingRead(BaseModel):
    printer_id: int | None
    slot_key: str | None
    tool_indexes: list[int]
    tool_slots: dict[int, str] = Field(default_factory=dict)


class ReplacementRead(BaseModel):
    spool_id: int
    spool_filament_id: int
    spool_selection_target: SpoolSelectionTarget
    name: str | None
    material: str
    color_hex: str | None
    location: str
    free_g: Grams
    loading: ManualLoadingRead


class RollRead(BaseModel):
    stock: StockRead
    tool_indexes: list[int]
    demand_g: Grams | None
    shortage_g: Grams | None
    loading: ManualLoadingRead
    replacements: list[ReplacementRead]


class ReservationAssessment(BaseModel):
    state: ReservationState
    reason: ReservationReason | None
    rolls: list[RollRead]


class ReservationPreview(ReservationAssessment):
    file_id: int
    plate_index: int | None
    printer_id: int | None
    quantity: int
    first_short_copy: int | None
    observation: ObservationRead


class MarginRead(BaseModel):
    margin_g: Grams
    etag: str


class QueueIdentity(BaseModel):
    job_id: int
    printer_id: int | None
    printer_name: str | None
    file_id: int
    plate_index: int | None


class PreservedPlanRole(BaseModel):
    tool_index: int | None
    material: str
    color_hex: str | None


class RequiredPlanMaterial(BaseModel):
    tool_index: int | None
    material: str


class QueuePlanRequirements(BaseModel):
    kind: Literal["unknown", "whole", "per_tool"]
    tool_indexes: list[int]
    demand_ready: bool
    preserved: list[PreservedPlanRole]
    required_materials: list[RequiredPlanMaterial] = Field(default_factory=list)


class ReleaseBlocker(BaseModel):
    code: (
        FeedHoldReason
        | Literal[
            "feed_assignment_incomplete", "material_mismatch_confirmation_required"
        ]
    )
    slot_key: str | None


class QueueRow(QueueIdentity, ReservationAssessment):
    held: bool
    planned: list[PlannedSpoolRead]
    plan_requirements: QueuePlanRequirements | None
    selection_target: SpoolSelectionTarget | None
    actions: list[Literal["reselect", "release"]]
    release_blocker: ReleaseBlocker | None = Field(
        default=None,
        description="Physical release blocker evaluated in focused job review.",
    )
    etag: str


class QueueShortage(QueueIdentity):
    rolls: list[RollRead]


class AccountingRoll(BaseModel):
    name: str
    remaining_g: float
    revision: int


class AccountingItem(BaseModel):
    production_attempt_id: int | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    local_rolls: dict[int, AccountingRoll] = Field(default_factory=dict)
    attempt_id: int
    job_id: int | None
    printer_id: int | None
    printer_name: str | None
    file_id: int | None
    plate_index: int | None
    spool_ids: list[int]
    receipt_id: int | None
    can_account: bool
    etag: str


class QueueReview(BaseModel):
    observation: ObservationRead
    margin: MarginRead
    total_jobs: int
    held_jobs: int
    first_shortage: QueueShortage | None
    jobs: list[QueueRow]
    spools: list[StockRead]
    accounting: list[AccountingItem]
    next_offset: int | None


class HeldPlanReceipt(BaseModel):
    job_id: int
    held: bool
    etag: str


class AttemptAccountingReceipt(BaseModel):
    attempt_id: int
    etag: str
