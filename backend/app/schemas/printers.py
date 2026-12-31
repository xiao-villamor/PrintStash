from __future__ import annotations

from typing import Any, Literal, Optional

from printstash_core.printers import (
    MotionAxis,
    PrintArtifactFormat,
    PrinterControl,
    TuningControl,
)
from printstash_core.printers.bambu_families import StartBlock
from printstash_core.printers.bambu_start_options import StartOption
from printstash_core.printers.catalog import SETUP_OPTIONS
from printstash_core.printers.creality_lan import creality_address
from printstash_core.printers.monitoring import monitor_address
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.db.models import (
    CompatibilityPolicy,
    JobPriority,
    OperatorGateState,
    Printer,
    PrinterProvider,
    PrinterRole,
    PrinterStatus,
    PrintJobState,
    RoutingStrategy,
    StartMode,
)
from app.schemas.editing import EditingBase
from app.schemas.feed_assignments import FeedAssignmentRead, FeedSelection
from app.schemas.instants import UtcInstant
from app.schemas.materials import CompatibilityConfirmation
from app.schemas.print_reviews import PrintReviewRead
from app.schemas.print_spools import SpoolPlanRequest
from app.schemas.production_costing import JobProductionCost
from app.schemas.start_options import StartOptions


def validate_remote_filename_value(value: Optional[str]) -> Optional[str]:
    if value is None:
        return value
    if not value.strip():
        return ""
    parts = value.replace("\\", "/").split("/")
    if value.startswith("/") or any(part.strip() in {"", ".", ".."} for part in parts):
        raise ValueError("remote_filename_invalid")
    if any(ord(char) < 32 for char in value):
        raise ValueError("remote_filename_invalid")
    return value


class PrinterCapabilities(BaseModel):
    can_start: bool
    can_pause: bool
    can_resume: bool
    can_cancel: bool
    can_live_status: bool
    can_upload: bool
    can_list_files: bool = False
    can_send_gcode: bool = False
    can_measure_consumption: bool = False
    can_report_material_state: bool = False
    can_import_history: bool = False
    controls: list[PrinterControl]
    support_notes: list[str] = Field(default_factory=list)
    unsupported_actions: list[str] = Field(default_factory=list)
    accepted_print_formats: list[PrintArtifactFormat] = Field(default_factory=list)


class PrintJobIdentityRead(BaseModel):
    """Identity reported by a printer; absent values stay absent."""

    display_name: Optional[str] = None
    task_id: Optional[str] = None
    subtask_id: Optional[str] = None
    project_id: Optional[str] = None
    profile_id: Optional[str] = None
    gcode_file: Optional[str] = None
    plate_index: Optional[int] = None


class PrintJobReportedMetadataRead(BaseModel):
    """Layer counters and nozzle diameter reported for this print."""

    current_layer: Optional[int] = None
    total_layers: Optional[int] = None
    nozzle_diameter: Optional[float] = None


class PrintJobReproducibilityErrorRead(BaseModel):
    code: str
    message: str


class PrintJobReproducibilityRead(BaseModel):
    """Evidence level and download seam for reproducible print history."""

    level: Literal["exact", "metadata", "basic"] = "basic"
    identity: PrintJobIdentityRead = Field(default_factory=PrintJobIdentityRead)
    metadata: PrintJobReportedMetadataRead = Field(
        default_factory=PrintJobReportedMetadataRead
    )
    error: Optional[PrintJobReproducibilityErrorRead] = None
    download_url: Optional[str] = None
    toolpath_preview_url: Optional[str] = None


class PrinterAccess(BaseModel):
    role: PrinterRole
    can_view: bool = True
    can_print: bool = False
    can_control: bool = False
    can_admin: bool = False


class PrinterPermissionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: PrinterRole


class PrinterPermissionRead(BaseModel):
    id: int
    user_id: int
    username: str
    printer_id: int
    role: PrinterRole
    created_at: UtcInstant
    updated_at: UtcInstant


class PrinterConnectionFields(BaseModel):
    moonraker_url: Optional[str] = Field(default=None, max_length=512)
    api_key: Optional[str] = Field(default=None, max_length=512)
    provider_variant: Optional[
        Literal[
            "generic",
            "elegoo_neptune4",
            "sovol_sv08",
            "sovol_sv06_ace",
            "sovol_zero",
            "snapmaker_u1",
            "ratrig_ratos",
            "voron_moonraker",
            "creality_k2",
            "qidi",
            "anycubic_rinkhals",
            "elegoo_centauri_carbon",
            "elegoo_centauri_carbon_2",
        ]
    ] = None
    bambu_host: Optional[str] = Field(default=None, max_length=255)
    bambu_serial: Optional[str] = Field(default=None, max_length=255)
    bambu_access_code: Optional[str] = Field(default=None, max_length=255)
    prusalink_url: Optional[str] = Field(default=None, max_length=512)
    prusalink_auth_mode: Optional[Literal["digest", "api_key"]] = None
    prusalink_username: Optional[str] = Field(default=None, max_length=128)
    prusalink_password: Optional[str] = Field(default=None, max_length=255)
    prusalink_api_key: Optional[str] = Field(default=None, max_length=255)
    elegoo_centauri_host: Optional[str] = Field(default=None, max_length=255)
    elegoo_centauri_access_code: Optional[str] = Field(default=None, max_length=255)
    elegoo_centauri_mainboard_id: Optional[str] = Field(default=None, max_length=128)
    octoprint_url: Optional[str] = Field(default=None, max_length=512)
    octoprint_api_key: Optional[str] = Field(default=None, max_length=255)
    creality_url: str | None = Field(default=None, max_length=512)
    duet_url: str | None = Field(default=None, max_length=512)
    duet_password: str | None = Field(
        default=None, max_length=255, repr=False, json_schema_extra={"writeOnly": True}
    )
    ultimaker_url: str | None = Field(default=None, max_length=512)
    raise3d_url: str | None = Field(default=None, max_length=512)
    raise3d_password: str | None = Field(
        default=None, max_length=255, repr=False, json_schema_extra={"writeOnly": True}
    )
    flashforge_url: str | None = Field(default=None, max_length=512)
    flashforge_serial: str | None = Field(default=None, max_length=128)
    flashforge_check_code: str | None = Field(
        default=None, max_length=255, repr=False, json_schema_extra={"writeOnly": True}
    )

    @field_validator("creality_url")
    @classmethod
    def validate_creality_address(cls, value: str | None) -> str | None:
        return (
            creality_address(value.strip()).rstrip("/") if value is not None else None
        )

    @field_validator("duet_url", "flashforge_url", "ultimaker_url", "raise3d_url")
    @classmethod
    def validate_monitor_address(
        cls, value: str | None, info: ValidationInfo
    ) -> str | None:
        if value is None:
            return None
        provider = str(info.field_name).removesuffix("_url")
        return str(monitor_address(value.strip(), provider)).rstrip("/")

    @field_validator("duet_password", "raise3d_password")
    @classmethod
    def validate_monitor_password(
        cls, value: str | None, info: ValidationInfo
    ) -> str | None:
        if value is not None and (not value.strip() or not value.isprintable()):
            raise ValueError(f"{info.field_name}_invalid")
        return value

    @field_validator("flashforge_serial", "flashforge_check_code")
    @classmethod
    def validate_flashforge_credentials(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.strip() or not value.isprintable():
            raise ValueError("flashforge_credentials_invalid")
        return value.strip()


class PrinterCreate(PrinterConnectionFields):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)
    provider: PrinterProvider = PrinterProvider.MOONRAKER
    model_name: Optional[str] = Field(default=None, max_length=128)
    notes: Optional[str] = Field(default=None, max_length=4096)
    group: Optional[str] = Field(default=None, max_length=128)
    provider_material_sync_enabled: bool = True
    operator_release_required: bool = False
    cost_profile_id: int | None = Field(default=None, gt=0)
    octoprint_key_request: str | None = Field(
        default=None,
        max_length=64,
        description="An allowed OctoPrint key request, in place of octoprint_api_key",
    )

    @model_validator(mode="after")
    def validate_provider_fields(self) -> "PrinterCreate":
        error = printer_connection_error(self)
        if self.octoprint_key_request is not None:
            if self.provider != PrinterProvider.OCTOPRINT or self.octoprint_api_key:
                raise ValueError("octoprint_key_request_not_applicable")
            if error == "octoprint_api_key_required":
                return self
        if error:
            raise ValueError(error)
        return self


class PrinterConnectionTest(BaseModel):
    """Whether a printer answered. ``code`` names the first step that failed."""

    ok: bool
    code: str | None


def printer_connection_error(printer: PrinterCreate | Printer) -> str | None:
    """Check the complete connection, including fields omitted from an edit."""
    if printer.provider_variant not in (None, "generic") and not any(
        option.variant == printer.provider_variant
        and option.provider_id.value == printer.provider.value
        for option in SETUP_OPTIONS
    ):
        return "provider_variant_mismatch"
    if printer.provider == PrinterProvider.CREALITY_LAN and not printer.creality_url:
        return "creality_url_required"
    if printer.provider == PrinterProvider.ULTIMAKER and not printer.ultimaker_url:
        return "ultimaker_url_required"
    if printer.provider == PrinterProvider.RAISE3D:
        if not printer.raise3d_url:
            return "raise3d_url_required"
        if not printer.raise3d_password:
            return "raise3d_password_required"
    if printer.provider == PrinterProvider.DUET and not printer.duet_url:
        return "duet_url_required"
    if printer.provider == PrinterProvider.MOONRAKER and not printer.moonraker_url:
        return "moonraker_url_required"
    if printer.provider == PrinterProvider.BAMBU_LAN:
        if not printer.bambu_host:
            return "bambu_host_required"
        if not printer.bambu_serial:
            return "bambu_serial_required"
        if not printer.bambu_access_code:
            return "bambu_access_code_required"
    if printer.provider == PrinterProvider.PRUSALINK:
        if not printer.prusalink_url:
            return "prusalink_url_required"
        if printer.prusalink_auth_mode == "digest":
            if not printer.prusalink_username or not printer.prusalink_password:
                return "prusalink_digest_credentials_required"
        elif printer.prusalink_auth_mode == "api_key":
            if not printer.prusalink_api_key:
                return "prusalink_api_key_required"
        else:
            return "prusalink_auth_mode_required"
    if printer.provider == PrinterProvider.ELEGOO_CENTAURI:
        if printer.provider_variant not in {
            "elegoo_centauri_carbon",
            "elegoo_centauri_carbon_2",
        }:
            return "elegoo_centauri_model_required"
        if not printer.elegoo_centauri_host:
            return "elegoo_centauri_host_required"
        if (
            printer.provider_variant == "elegoo_centauri_carbon_2"
            and not printer.elegoo_centauri_access_code
        ):
            return "elegoo_centauri_access_code_required"
    if printer.provider == PrinterProvider.OCTOPRINT:
        if not printer.octoprint_url:
            return "octoprint_url_required"
        if not printer.octoprint_api_key:
            return "octoprint_api_key_required"
    if printer.provider == PrinterProvider.FLASHFORGE:
        if not printer.flashforge_url:
            return "flashforge_url_required"
        if not printer.flashforge_serial:
            return "flashforge_serial_required"
        if not printer.flashforge_check_code:
            return "flashforge_check_code_required"
    return None


class PrinterUpdate(PrinterConnectionFields):
    model_config = ConfigDict(extra="forbid")

    provider: Optional[PrinterProvider] = None
    name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    model_name: Optional[str] = Field(default=None, max_length=128)
    notes: Optional[str] = Field(default=None, max_length=4096)
    group: Optional[str] = Field(default=None, max_length=128)
    provider_material_sync_enabled: Optional[bool] = None
    operator_release_required: Optional[bool] = None
    cost_profile_id: int | None = Field(default=None, gt=0)


class PrinterRead(EditingBase):
    id: int
    name: str
    provider: PrinterProvider
    moonraker_url: str
    has_api_key: bool
    provider_variant: Optional[str] = None
    bambu_host: Optional[str] = None
    bambu_serial: Optional[str] = None
    has_bambu_access_code: bool = False
    prusalink_url: Optional[str] = None
    prusalink_auth_mode: Optional[str] = None
    prusalink_username: Optional[str] = None
    has_prusalink_password: bool = False
    has_prusalink_api_key: bool = False
    elegoo_centauri_host: Optional[str] = None
    elegoo_centauri_mainboard_id: Optional[str] = None
    has_elegoo_centauri_access_code: bool = False
    octoprint_url: Optional[str] = None
    has_octoprint_api_key: bool = False
    creality_url: str | None = None
    duet_url: str | None = None
    has_duet_password: bool = False
    ultimaker_url: str | None = None
    raise3d_url: str | None = None
    has_raise3d_password: bool = False
    flashforge_url: str | None = None
    flashforge_serial: str | None = None
    has_flashforge_check_code: bool = False
    model_name: Optional[str] = None
    detected_model: Optional[str] = None
    capabilities: PrinterCapabilities
    start_block: StartBlock | None = None
    start_options: list[StartOption] = Field(default_factory=list)
    access: PrinterAccess
    notes: Optional[str] = None
    group: Optional[str] = None
    is_default: bool = False
    drain_mode: bool = False
    drain_reason: Optional[str] = None
    drain_updated_at: Optional[UtcInstant] = None
    provider_material_sync_enabled: bool = True
    operator_release_required: bool = False
    cost_profile_id: int | None = None
    status: PrinterStatus
    last_seen_at: Optional[UtcInstant] = None
    last_error: Optional[str] = None
    created_at: UtcInstant
    updated_at: UtcInstant


class MoonrakerConfigRead(BaseModel):
    printer_id: int
    server_info: dict[str, Any] = Field(default_factory=dict)
    printer_info: dict[str, Any] = Field(default_factory=dict)
    moonraker_config: dict[str, Any] = Field(default_factory=dict)
    klipper_config: dict[str, Any] = Field(default_factory=dict)


class SendToPrinter(SpoolPlanRequest):
    feed_assignment: list[FeedSelection] = Field(default_factory=list, max_length=256)
    """Upload (and optionally start) an Artifact.

    Spool labels are caller-supplied (the UI already has the spool list) and
    cached for readable history without a backend Spoolman round-trip.
    """

    model_config = ConfigDict(extra="forbid")

    start_options: StartOptions = Field(default_factory=dict)
    file_id: int = Field(gt=0)
    plate_index: int | None = Field(default=None, ge=0)
    start_print: bool = False
    remote_filename: Optional[str] = Field(default=None, max_length=512)
    compatibility_policy: CompatibilityPolicy = CompatibilityPolicy.SAFE
    compatibility_confirmation: CompatibilityConfirmation | None = None

    @field_validator("remote_filename")
    @classmethod
    def validate_remote_filename(cls, value: Optional[str]) -> Optional[str]:
        return validate_remote_filename_value(value.strip() if value else value)


class StartPrinterFile(BaseModel):
    feed_assignment: list[FeedSelection] = Field(default_factory=list, max_length=256)
    model_config = ConfigDict(extra="forbid")

    remote_filename: str = Field(min_length=1, max_length=512)
    start_options: StartOptions = Field(default_factory=dict)
    file_id: Optional[int] = Field(default=None, gt=0)

    @field_validator("remote_filename")
    @classmethod
    def validate_remote_filename(cls, value: str) -> str:
        cleaned = validate_remote_filename_value(value)
        if not cleaned:
            raise ValueError("remote_filename_invalid")
        return cleaned


class SetTemperature(BaseModel):
    model_config = ConfigDict(extra="forbid")

    heater: Literal["extruder", "bed"]
    # Sanity caps only — Klipper enforces each heater's real ``max_temp`` and
    # rejects out-of-range targets. This just stops obvious typos.
    target: float = Field(ge=0, le=500)


class HomeAxes(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Empty/None homes all axes (G28). Otherwise a subset like "xy".
    axes: Optional[str] = Field(default=None, max_length=3)

    @field_validator("axes")
    @classmethod
    def validate_axes(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        cleaned = value.strip().lower()
        if not cleaned:
            return None
        if any(c not in "xyz" for c in cleaned) or len(set(cleaned)) != len(cleaned):
            raise ValueError("axes_invalid")
        return cleaned


class JogPrinter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    axis: MotionAxis
    distance: float = Field(
        strict=True,
        ge=-10,
        le=10,
        allow_inf_nan=False,
        description="Signed distance in millimeters. Magnitude must be at least 0.1.",
    )

    @field_validator("distance")
    @classmethod
    def validate_distance(cls, value: float) -> float:
        if abs(value) < 0.1:
            raise ValueError("distance_below_minimum")
        return value


class ExtrudeFilament(BaseModel):
    model_config = ConfigDict(extra="forbid")

    distance: float = Field(
        strict=True,
        ge=-50,
        le=50,
        allow_inf_nan=False,
        description="Signed filament distance in millimeters. Magnitude must be at least 0.1.",
    )

    @field_validator("distance")
    @classmethod
    def validate_distance(cls, value: float) -> float:
        return JogPrinter.validate_distance(value)


class TunePrinter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    control: TuningControl
    percent: float = Field(
        strict=True,
        ge=0,
        le=150,
        allow_inf_nan=False,
        description="0–100 for the part-cooling fan and 50–150 for speed or flow.",
    )

    @model_validator(mode="after")
    def validate_control_range(self) -> TunePrinter:
        if self.control is TuningControl.FAN:
            if self.percent > 100:
                raise ValueError("fan_percent_out_of_range")
        elif self.percent < 50:
            raise ValueError("override_percent_out_of_range")
        return self


class EarlierAttemptRead(BaseModel):
    """Where a retried job failed before; the reader sees only their printers."""

    printer_id: int | None
    printer_name: str | None
    error: str | None
    failed_at: UtcInstant


class PrintJobRead(BaseModel):
    id: int
    printer_id: Optional[int]
    file_id: int
    model_id: int
    display_name: str = Field(
        description="The Library name of the printed file, or the name the printer gave."
    )
    model_name: Optional[str] = Field(
        description="The Model of the printed file; null when the reader cannot see it."
    )
    remote_filename: str
    state: PrintJobState
    is_print: bool = Field(
        description="Whether a print began. A file that was only sent also completes."
    )
    progress: float
    elapsed_known: bool = Field(
        description="Whether finished_at - started_at is how long it printed."
    )
    actual_duration_s: int | None = None
    production_cost: JobProductionCost | None = None
    source: str
    external_display_name: Optional[str]
    external_task_id: Optional[str]
    external_subtask_id: Optional[str]
    external_project_id: Optional[str]
    external_profile_id: Optional[str]
    external_gcode_file: Optional[str]
    external_plate_index: Optional[int]
    plate_index: int | None
    external_current_layer: Optional[int]
    external_total_layers: Optional[int]
    external_nozzle_diameter: Optional[float]
    artifact_evidence: str
    artifact_capture_error: Optional[str]
    artifact_capture_error_code: Optional[str] = None
    artifact_capture_error_message: Optional[str] = None
    reproducibility_level: Literal["exact", "metadata", "basic"] = "basic"
    identity: PrintJobIdentityRead = Field(default_factory=PrintJobIdentityRead)
    metadata: PrintJobReportedMetadataRead = Field(
        default_factory=PrintJobReportedMetadataRead
    )
    reproducibility: PrintJobReproducibilityRead = Field(
        default_factory=PrintJobReproducibilityRead
    )
    download_url: Optional[str] = None
    toolpath_preview_url: Optional[str] = None
    error: Optional[str]
    routing_strategy: RoutingStrategy
    queue_position: int
    provider_job_id: Optional[str]
    hold_reason: str | None = None
    start_mode: StartMode | None = None
    scheduled_start_at: Optional[UtcInstant] = None
    latest_start_at: Optional[UtcInstant] = None
    # Fleet can explain a pause without exposing the administrator's inventory.
    stock_held: bool = Field(default=False, exclude_if=lambda held: not held)
    feed_assignment: list[FeedAssignmentRead] = Field(default_factory=list)
    blocked_reason: Optional[str]
    dispatch_claimed_at: Optional[UtcInstant]
    dispatch_attempts: int
    retryable: bool
    requested_by: Optional[int]
    batch_id: Optional[int] = None
    copy_index: Optional[int] = None
    batch_quantity: int | None = Field(
        default=None, description="How many copies the whole batch has."
    )
    waits_for_maintenance_until: UtcInstant | None = None
    earlier_attempts: list[EarlierAttemptRead] = Field(default_factory=list)
    priority: JobPriority = JobPriority.NORMAL
    target_group: Optional[str] = None
    compatibility_policy: CompatibilityPolicy = CompatibilityPolicy.SAFE
    material_override_by: Optional[int] = None
    material_override_at: Optional[UtcInstant] = None
    operator_gate_state: OperatorGateState = OperatorGateState.NOT_REQUIRED
    operator_decided_by: Optional[int] = None
    operator_decided_at: Optional[UtcInstant] = None
    spool_id: Optional[int]
    spool_name: Optional[str]
    finish_photo_id: int | None = None
    review: PrintReviewRead | None = None
    can_review: bool = False
    started_at: Optional[UtcInstant]
    finished_at: Optional[UtcInstant]
    created_at: UtcInstant
    updated_at: UtcInstant


class PrinterFileRead(BaseModel):
    id: int
    delete_etag: str = Field(
        description="Send this exact value in If-Match to delete the observed file."
    )
    printer_id: int
    printer_name: Optional[str] = None
    file_id: Optional[int] = None
    model_id: Optional[int] = None
    model_name: Optional[str] = None
    original_filename: Optional[str] = None
    plate_index: int | None = None
    remote_filename: str
    size_bytes: Optional[int] = None
    sha256: Optional[str] = None
    matched_by: str
    modified_at: Optional[UtcInstant] = None
    last_seen_at: UtcInstant
    missing_since: Optional[UtcInstant] = None
    created_at: UtcInstant
    updated_at: UtcInstant
