from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Optional

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from app.db.models import (
    CompatibilityPolicy,
    JobPriority,
    PrinterStatus,
    PrintJobState,
    RoutingStrategy,
)
from app.db.models.energy import EnergyHealth
from app.db.models.types import DISPATCH_OUTCOME_UNKNOWN as UNKNOWN_DISPATCH_CODE
from app.schemas.feed_assignments import FeedSelection
from app.schemas.instants import (
    InputInstant,
    UtcInstant,
    VersionInstant,
    utc_input_validator,
)
from app.schemas.materials import CompatibilityConfirmation
from app.schemas.print_spools import SpoolPlanRequest, SpoolSelectionTarget
from app.schemas.print_start import StartAsap, StartRequest
from app.schemas.printers import PrintJobRead
from app.schemas.start_options import StartOptions


class QueueJobCreate(SpoolPlanRequest):
    model_config = ConfigDict(extra="forbid")

    feed_assignment: list[FeedSelection] = Field(default_factory=list, max_length=256)
    start_options: StartOptions = Field(default_factory=dict)
    file_id: int = Field(gt=0)
    plate_index: int | None = Field(default=None, ge=0)
    strategy: RoutingStrategy = RoutingStrategy.MANUAL
    printer_id: Optional[int] = Field(default=None, gt=0)
    priority: JobPriority = JobPriority.NORMAL
    target_group: Optional[str] = Field(default=None, max_length=128)
    compatibility_policy: CompatibilityPolicy = CompatibilityPolicy.SAFE
    compatibility_confirmation: CompatibilityConfirmation | None = None
    start: StartRequest = StartAsap()

    @model_validator(mode="after")
    def manual_requires_printer(self) -> "QueueJobCreate":
        if self.strategy == RoutingStrategy.MANUAL and self.printer_id is None:
            raise ValueError("printer_id_required")
        return self


class QueueJobUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    feed_assignment: list[FeedSelection] | None = Field(default=None, max_length=256)
    strategy: Optional[RoutingStrategy] = None
    printer_id: Optional[int] = Field(default=None, gt=0)
    queue_position: Optional[int] = Field(default=None, ge=1)
    expected_updated_at: Optional[VersionInstant] = None
    priority: Optional[JobPriority] = None
    target_group: Optional[str] = Field(default=None, max_length=128)
    compatibility_policy: Optional[CompatibilityPolicy] = None
    compatibility_confirmation: CompatibilityConfirmation | None = None
    start: StartRequest | None = Field(
        default=None,
        description=(
            "Omit to keep the current start. It covers every waiting copy of a batch."
        ),
    )


class ActiveJobResolution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolution: Literal["cancelled", "failed"]


class DispatchOutcomeResolution(BaseModel):
    resolution: Literal["printed", "did_not_print"]


class BatchRouting(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strategy: RoutingStrategy = RoutingStrategy.LEAST_BUSY
    printer_id: Optional[int] = Field(default=None, gt=0)
    target_group: Optional[str] = Field(default=None, max_length=128)
    priority: JobPriority = JobPriority.NORMAL
    compatibility_policy: CompatibilityPolicy = CompatibilityPolicy.SAFE
    compatibility_confirmation: CompatibilityConfirmation | None = None
    spool_id: Optional[int] = None
    spool_name: Optional[str] = Field(default=None, max_length=256)
    spool_filament_id: Optional[int] = None
    spool_selection_target: SpoolSelectionTarget | None = None

    @model_validator(mode="after")
    def validate_target(self) -> "BatchRouting":
        if self.strategy == RoutingStrategy.MANUAL and self.printer_id is None:
            raise ValueError("printer_id_required")
        if self.strategy != RoutingStrategy.MANUAL and self.spool_id is not None:
            raise ValueError("automatic_batch_spool_not_allowed")
        return self


class BatchCreate(BatchRouting):
    feed_assignment: list[FeedSelection] = Field(default_factory=list, max_length=256)
    start_options: StartOptions = Field(default_factory=dict)
    file_id: int = Field(gt=0)
    plate_index: int | None = Field(default=None, ge=0)
    quantity: int = Field(gt=0)
    start: StartRequest = StartAsap()


class BatchConflict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    detail: (
        Literal[
            "material_mismatch_confirmation_required",
            "enqueue_request_conflict",
            "start_option_unsupported",
        ]
        | Annotated[str, Field(pattern=r"^feed_.+")]
    )


class PrintBatchRead(BaseModel):
    id: int
    file_id: int
    model_id: int
    quantity: int
    routing_strategy: RoutingStrategy
    priority: JobPriority
    target_group: Optional[str] = None
    compatibility_policy: CompatibilityPolicy
    requested_by: Optional[int] = None
    created_at: UtcInstant
    updated_at: UtcInstant
    jobs: list[PrintJobRead] = Field(default_factory=list)


class OperatorDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["release", "hold"]


class PrinterRoutingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_default: Optional[bool] = None
    drain_mode: Optional[bool] = None
    drain_reason: Optional[str] = Field(default=None, max_length=512)


class PrinterRoutingRead(BaseModel):
    printer_id: int
    is_default: bool
    drain_mode: bool
    drain_reason: Optional[str] = None
    drain_updated_at: Optional[UtcInstant] = None


MaintenanceWindowBound = Annotated[
    datetime, utc_input_validator("maintenance_window_invalid")
]


class MaintenanceWindowCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    starts_at: MaintenanceWindowBound
    ends_at: MaintenanceWindowBound
    reason: Optional[str] = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def valid_range(self) -> "MaintenanceWindowCreate":
        if self.ends_at <= self.starts_at:
            raise ValueError("maintenance_window_invalid")
        return self


class MaintenanceWindowRead(BaseModel):
    id: int
    printer_id: int
    starts_at: UtcInstant
    ends_at: UtcInstant
    reason: Optional[str] = None
    created_at: UtcInstant
    updated_at: UtcInstant


class MaintenanceWindowUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    starts_at: Optional[MaintenanceWindowBound] = None
    ends_at: Optional[MaintenanceWindowBound] = None
    reason: Optional[str] = Field(default=None, max_length=512)


def _require_log_text(value: str) -> str:
    if not value.strip():
        raise ValueError("maintenance_log_field_required")
    return value


MaintenanceCategory = Annotated[
    str, Field(min_length=1, max_length=64), AfterValidator(_require_log_text)
]
MaintenanceNote = Annotated[
    str, Field(min_length=1, max_length=4096), AfterValidator(_require_log_text)
]


class MaintenanceLogCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    performed_at: Optional[InputInstant] = None
    category: MaintenanceCategory
    note: MaintenanceNote
    counter_value: Optional[float] = None
    counter_unit: Optional[str] = Field(default=None, max_length=32)


class MaintenanceLogRead(BaseModel):
    id: int
    printer_id: int
    performed_at: UtcInstant
    category: str
    note: Optional[str] = None
    counter_value: Optional[float] = None
    counter_unit: Optional[str] = None
    created_at: UtcInstant
    updated_at: UtcInstant


class MaintenanceLogUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    performed_at: InputInstant | SkipJsonSchema[None] = None
    category: MaintenanceCategory | SkipJsonSchema[None] = None
    note: MaintenanceNote | SkipJsonSchema[None] = None
    counter_value: Optional[float] = None
    counter_unit: Optional[str] = Field(default=None, max_length=32)

    @field_validator("performed_at", "category", "note")
    @classmethod
    def always_recorded[T](cls, value: T | None) -> T:
        """Omit a field to keep it: every record has these three."""
        if value is None:
            raise ValueError("maintenance_log_field_required")
        return value


class FleetLoadedSlot(BaseModel):
    slot_key: str
    label: str
    material_type: str | None
    material_brand: str | None
    spool_filament_id: int | None
    color_hex: str | None
    # The recorded Spoolman spool in this slot, when one is assigned.
    spool_id: int | None = None
    spool_name: str | None = None
    # Provider-reported fill level (0-100), such as a Bambu AMS tray estimate.
    remain_percent: float | None = Field(default=None, ge=0, le=100)


class FleetPrinterPower(BaseModel):
    """The smart outlet bound to a printer, read-only."""

    connection_name: str
    health: EnergyHealth
    # Latest power report from the last ten minutes, or null when none is recent.
    watts: float | None
    observed_at: UtcInstant | None


class FleetSpoolLevel(BaseModel):
    printer_id: int
    slot_key: str
    spool_id: int
    remaining_weight: float | None
    used_weight: float | None


class FleetSpoolLevels(BaseModel):
    """Spoolman amounts for spools loaded in the caller's printers only."""

    status: Literal["available", "not_configured", "unavailable"]
    # When the inventory was last read; null when no read was needed or possible.
    read_at: UtcInstant | None
    levels: list[FleetSpoolLevel]


class FleetPrinterTelemetry(BaseModel):
    nozzle_c: float | None = None
    bed_c: float | None = None
    part_fan_speed: float | None = Field(default=None, ge=0, le=1)


class FleetPrinterBoardRead(BaseModel):
    printer_id: int
    name: str
    status: str
    progress: float | None = None
    remaining_minutes: int | None = None
    group: Optional[str] = None
    loaded_slots: list[str] = Field(default_factory=list)
    loaded_material_slots: list[FleetLoadedSlot] = Field(default_factory=list)
    power: FleetPrinterPower | None = None
    telemetry: FleetPrinterTelemetry | None = None
    nozzle_diameter_mm: float | None = None
    current_job_id: int | None = None
    current_job_name: str | None = None
    current_priority: JobPriority | None = None
    next_job_id: int | None = None
    next_job_name: str | None = None
    next_priority: JobPriority | None = None
    next_start_at: UtcInstant | None = Field(
        default=None,
        description="Null once the job may start, or when it was never given a time.",
    )
    drain_mode: bool = False
    maintenance: bool = False
    failure_suspected: bool = False
    pending_operator_release: bool = False


class FleetSummary(BaseModel):
    total_printers: int
    queued_jobs: int
    active_jobs: int
    draining_printers: int
    maintenance_printers: int
    attention_jobs: int
    printers: list[FleetPrinterBoardRead] = Field(default_factory=list)


class FleetAttentionKind(StrEnum):
    FAILURE_SUSPECTED = "failure_suspected"
    DISPATCH_OUTCOME_UNKNOWN = UNKNOWN_DISPATCH_CODE
    PAUSED = "paused"
    ERROR = "error"
    PENDING_RELEASE = "pending_release"
    BLOCKED = "blocked"


class FleetOverviewPrinter(BaseModel):
    id: int
    name: str


class FleetOverviewModel(BaseModel):
    id: int
    name: str
    thumbnail_url: str | None


class FleetOverviewJob(BaseModel):
    id: int
    state: PrintJobState
    model: FleetOverviewModel | None
    start_at: UtcInstant | None = Field(
        description="Null once the job may start, or when it was never given a time."
    )


class FleetAttentionRead(BaseModel):
    kind: FleetAttentionKind
    updated_at: UtcInstant
    printer: FleetOverviewPrinter | None
    job: FleetOverviewJob | None


class FleetRunningRead(BaseModel):
    printer: FleetOverviewPrinter
    status: PrinterStatus
    progress: float | None = Field(ge=0, le=1)
    observed_at: UtcInstant | None
    estimated_finish_at: UtcInstant | None
    current_job: FleetOverviewJob | None
    next_job: FleetOverviewJob | None


class FleetOverviewRead(BaseModel):
    has_printers: bool
    attention: list[FleetAttentionRead]
    running: list[FleetRunningRead]
