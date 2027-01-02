"""Printers, materials, print history and multipart manufacturing records."""

from typing import ClassVar, Optional
from uuid import uuid4

from printstash_core.printers.bambu_start_options import StartOption
from pydantic import NaiveDatetime
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, column_property
from sqlmodel import Field, select

from app.core.time import ensure_utc, utcnow
from app.db.encrypted import EncryptedText
from app.db.enum_columns import EnumText, enum_check

from .base import SQLModel
from .library import LibraryRevision
from .types import (
    DISPATCH_OUTCOME_UNKNOWN,
    CompatibilityPolicy,
    DispatchResolution,
    FailureCategory,
    FeedChangeKind,
    FeedHoldReason,
    JobPriority,
    MaterialPresenceBasis,
    MaterialSlotState,
    MaterialSource,
    OperatorGateState,
    PrinterProvider,
    PrinterStatus,
    PrintJobState,
    PrintSpoolRole,
    RestoreHoldReason,
    RoutingStrategy,
    ScheduleHoldReason,
    StartMode,
)


class FilamentProfile(SQLModel, table=True):
    """Local slicer filament preset with cost data for per-part estimates."""

    __tablename__ = "filament_profiles"

    id: Optional[int] = Field(default=None, primary_key=True)
    edit_version: int = Field(
        default=1, sa_column=Column(BigInteger, nullable=False, server_default="1")
    )
    # A hard-deleted preset ID may be reused by SQLite. Its editing identity may not.
    edit_identity: str = Field(default_factory=lambda: uuid4().hex, max_length=32)
    database_epoch: ClassVar[Mapped[str]]

    name: str = Field(max_length=128, unique=True, index=True)
    material_type: Optional[str] = Field(default=None, max_length=64, index=True)
    material_brand: Optional[str] = Field(default=None, max_length=128, index=True)
    cost_per_kg: Optional[float] = None
    notes: Optional[str] = None

    # When set, this preset is a read-only mirror of a Spoolman filament (the
    # source of truth). Sync keeps cost/material/density/diameter aligned; the
    # API rejects local edits/deletes of linked presets. Cleared (reverting the
    # preset to a local-only, editable one) when its Spoolman filament is gone.
    spoolman_filament_id: Optional[int] = Field(default=None, index=True)
    # Physical filament properties Spoolman knows but local presets historically
    # didn't — used for accurate mm→grams when a synced spool is selected.
    density_g_cm3: Optional[float] = None
    diameter_mm: Optional[float] = None
    custom_fields: dict | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True), nullable=True)
    )

    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class PrinterProfile(SQLModel, table=True):
    """Local slicer printer preset detected from uploaded jobs."""

    __tablename__ = "printer_profiles"

    id: Optional[int] = Field(default=None, primary_key=True)
    edit_version: int = Field(
        default=1, sa_column=Column(BigInteger, nullable=False, server_default="1")
    )
    # A hard-deleted preset ID may be reused by SQLite. Its editing identity may not.
    edit_identity: str = Field(default_factory=lambda: uuid4().hex, max_length=32)
    database_epoch: ClassVar[Mapped[str]]

    name: str = Field(max_length=128, unique=True, index=True)
    printer_model: Optional[str] = Field(default=None, max_length=128, index=True)
    slicer_name: Optional[str] = Field(default=None, max_length=64, index=True)
    nozzle_diameter_mm: Optional[float] = None
    notes: Optional[str] = None
    expenses: Optional[dict[str, float]] = Field(
        default=None, sa_column=Column(JSON(none_as_null=True), nullable=True)
    )

    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class PricingTemplate(SQLModel, table=True):
    __tablename__ = "pricing_templates"
    __table_args__ = (
        CheckConstraint(
            "margin_percent >= 0 AND margin_percent <= 99.99",
            name="margin_percent_range",
        ),
        CheckConstraint(
            "tax_percent >= 0 AND tax_percent <= 100", name="tax_percent_range"
        ),
    )

    id: str = Field(
        default_factory=lambda: uuid4().hex, primary_key=True, max_length=32
    )
    name: str = Field(unique=True, max_length=200)
    margin_percent: float
    tax_percent: float


for _profile in (FilamentProfile, PrinterProfile):
    _profile.database_epoch = column_property(
        select(LibraryRevision.epoch).where(LibraryRevision.id == 1).scalar_subquery()
    )


# ---------------------------------------------------------------------------
# Printers & Print Jobs (Stage 3 — Klipper / Moonraker integration)
# ---------------------------------------------------------------------------


class Printer(SQLModel, table=True):
    __tablename__ = "printers"
    __table_args__ = (
        enum_check("provider", PrinterProvider),
        Index(
            "uq_printers_live_default",
            "is_default",
            unique=True,
            sqlite_where=text("is_default = 1 AND deleted_at IS NULL"),
            postgresql_where=text("is_default IS TRUE AND deleted_at IS NULL"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    edit_version: int = Field(
        default=1, sa_column=Column(BigInteger, nullable=False, server_default="1")
    )
    edit_epoch: ClassVar[Mapped[str]]
    dispatch_grant: ClassVar[Mapped[str | None]]
    name: str = Field(max_length=128)
    provider: PrinterProvider = Field(
        default=PrinterProvider.MOONRAKER,
        sa_column=Column(EnumText(PrinterProvider), nullable=False, index=True),
    )
    # Base URL of Moonraker, e.g. "http://mainsailos.local" or "http://10.0.0.42:7125".
    moonraker_url: str = Field(default="", max_length=512)
    api_key: Optional[str] = Field(
        default=None, sa_column=Column(EncryptedText(), nullable=True)
    )
    provider_variant: Optional[str] = Field(default=None, max_length=64)
    bambu_host: Optional[str] = Field(default=None, max_length=255)
    bambu_serial: Optional[str] = Field(default=None, max_length=128)
    bambu_access_code: Optional[str] = Field(
        default=None, sa_column=Column(EncryptedText(), nullable=True)
    )
    prusalink_url: Optional[str] = Field(default=None, max_length=512)
    prusalink_auth_mode: Optional[str] = Field(default=None, max_length=32)
    prusalink_username: Optional[str] = Field(default=None, max_length=128)
    prusalink_password: Optional[str] = Field(
        default=None, sa_column=Column(EncryptedText(), nullable=True)
    )
    prusalink_api_key: Optional[str] = Field(
        default=None, sa_column=Column(EncryptedText(), nullable=True)
    )
    elegoo_centauri_host: Optional[str] = Field(default=None, max_length=255)
    elegoo_centauri_access_code: Optional[str] = Field(
        default=None, sa_column=Column(EncryptedText(), nullable=True)
    )
    elegoo_centauri_mainboard_id: Optional[str] = Field(default=None, max_length=128)
    octoprint_url: Optional[str] = Field(default=None, max_length=512)
    octoprint_api_key: Optional[str] = Field(
        default=None, sa_column=Column(EncryptedText(), nullable=True)
    )
    creality_url: str | None = Field(default=None, max_length=512)
    duet_url: str | None = Field(default=None, max_length=512)
    duet_password: str | None = Field(
        default=None, sa_column=Column(EncryptedText(), nullable=True)
    )
    ultimaker_url: str | None = Field(default=None, max_length=512)
    raise3d_url: str | None = Field(default=None, max_length=512)
    raise3d_password: str | None = Field(
        default=None, sa_column=Column(EncryptedText(), nullable=True)
    )
    flashforge_url: str | None = Field(default=None, max_length=512)
    flashforge_serial: str | None = Field(default=None, max_length=128)
    flashforge_check_code: str | None = Field(
        default=None, sa_column=Column(EncryptedText(), nullable=True)
    )
    # Hardware model label shown on the printer card. ``model_name`` is a
    # user-set override; ``detected_model`` is a best-effort guess from
    # provider_variant/bambu_serial, recomputed on create/update. Display
    # precedence is model_name, falling back to detected_model.
    model_name: Optional[str] = Field(default=None, max_length=128)
    detected_model: Optional[str] = Field(default=None, max_length=128)
    cost_profile_id: int | None = Field(
        default=None, foreign_key="printer_profiles.id", ondelete="SET NULL", index=True
    )
    notes: Optional[str] = None
    group: Optional[str] = Field(default=None, max_length=128, index=True)
    is_default: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="0", index=True),
    )
    drain_mode: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="0", index=True),
    )
    drain_reason: Optional[str] = Field(default=None, max_length=512)
    drain_updated_at: Optional[NaiveDatetime] = None
    provider_material_sync_enabled: bool = Field(
        default=True,
        sa_column=Column(Boolean, nullable=False, server_default="1"),
    )
    operator_release_required: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="0", index=True),
    )
    photo_on_finish: bool = Field(
        default=True,
        sa_column=Column(Boolean, nullable=False, server_default="1"),
    )

    # Cached liveness info (refreshed by the live-state worker).
    status: PrinterStatus = Field(default=PrinterStatus.UNKNOWN, index=True)
    last_seen_at: Optional[NaiveDatetime] = None
    last_error: Optional[str] = Field(default=None, max_length=512)

    deleted_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    deleted_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_by: Optional[int] = Field(default=None, foreign_key="users.id")
    updated_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class PrinterDispatchGrant(SQLModel, table=True):
    """A superuser's permission to send files and commands to one printer.

    It holds for the connection it was given for: ``connection_digest``
    recognises that address and credential, and anything else needs a new grant.
    """

    __tablename__ = "printer_dispatch_grants"
    __audit_exclude__: ClassVar[bool] = True

    printer_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("printers.id", ondelete="CASCADE"), primary_key=True
        )
    )
    address: str = Field(max_length=512)
    connection_digest: str = Field(max_length=64)
    granted_by: int | None = Field(foreign_key="users.id", ondelete="SET NULL")
    granted_at: NaiveDatetime = Field(default_factory=utcnow)


# Read the settings version and database history together, without per-row queries.
Printer.edit_epoch = column_property(
    select(LibraryRevision.epoch).where(LibraryRevision.id == 1).scalar_subquery()
)
Printer.dispatch_grant = column_property(
    select(PrinterDispatchGrant.connection_digest)
    .where(PrinterDispatchGrant.printer_id == Printer.id)
    .correlate_except(PrinterDispatchGrant)
    .scalar_subquery()
)


class PrinterTool(SQLModel, table=True):
    __tablename__ = "printer_tools"
    __table_args__ = (
        UniqueConstraint(
            "printer_id", "source", "tool_key", name="uq_printer_tools_source_key"
        ),
        enum_check("source", MaterialSource),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    printer_id: int = Field(foreign_key="printers.id", index=True)
    tool_key: str = Field(default="tool0", max_length=64)
    label: str = Field(default="Tool 0", max_length=128)
    nozzle_diameter_mm: Optional[float] = None
    source: MaterialSource = Field(
        default=MaterialSource.MANUAL,
        sa_column=Column(
            EnumText(MaterialSource), nullable=False, server_default="manual"
        ),
    )
    observed_at: Optional[NaiveDatetime] = None
    created_by: Optional[int] = Field(default=None, foreign_key="users.id")
    updated_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class PrinterMaterialSlot(SQLModel, table=True):
    __tablename__ = "printer_material_slots"
    __table_args__ = (
        UniqueConstraint(
            "printer_id",
            "source",
            "slot_key",
            name="uq_printer_material_slot_source_key",
        ),
        enum_check("source", MaterialSource),
        enum_check("presence_basis", MaterialPresenceBasis),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    printer_id: int = Field(foreign_key="printers.id", index=True)
    slot_key: str = Field(max_length=64)
    label: str = Field(max_length=128)
    tool_key: Optional[str] = Field(default=None, max_length=64)
    state: MaterialSlotState = Field(
        default=MaterialSlotState.UNKNOWN,
        sa_column=Column(
            SAEnum(MaterialSlotState),
            nullable=False,
            server_default="UNKNOWN",
            index=True,
        ),
    )
    source: MaterialSource = Field(
        default=MaterialSource.MANUAL,
        sa_column=Column(
            EnumText(MaterialSource), nullable=False, server_default="manual"
        ),
    )
    presence_basis: MaterialPresenceBasis = Field(
        default=MaterialPresenceBasis.UNKNOWN,
        sa_column=Column(
            EnumText(MaterialPresenceBasis), nullable=False, server_default="unknown"
        ),
    )
    # Reported by the printer or Spoolman as free text; display only.
    material_type: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    material_brand: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    color_hex: Optional[str] = Field(default=None, max_length=16)
    tray_uuid: str | None = Field(default=None, max_length=128)
    tray_info_idx: str | None = Field(default=None, max_length=128)
    remain_percent: float | None = None
    spool_id: Optional[int] = Field(default=None, index=True)
    spool_name: Optional[str] = Field(default=None, max_length=256)
    spool_filament_id: Optional[int] = Field(default=None, index=True)
    observed_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    created_by: Optional[int] = Field(default=None, foreign_key="users.id")
    updated_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class PrintBatch(SQLModel, table=True):
    __tablename__ = "print_batches"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_print_batches_quantity_positive"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    file_id: int = Field(foreign_key="files.id", index=True)
    model_id: int = Field(foreign_key="models.id", index=True)
    quantity: int
    routing_strategy: RoutingStrategy = Field(
        default=RoutingStrategy.LEAST_BUSY,
        sa_column=Column(
            SAEnum(RoutingStrategy), nullable=False, server_default="LEAST_BUSY"
        ),
    )
    priority: JobPriority = Field(
        default=JobPriority.NORMAL,
        sa_column=Column(SAEnum(JobPriority), nullable=False, server_default="NORMAL"),
    )
    target_group: Optional[str] = Field(default=None, max_length=128, index=True)
    compatibility_policy: CompatibilityPolicy = Field(
        default=CompatibilityPolicy.SAFE,
        sa_column=Column(
            SAEnum(CompatibilityPolicy), nullable=False, server_default="SAFE"
        ),
    )
    requested_by: Optional[int] = Field(
        default=None, foreign_key="users.id", index=True
    )
    created_by: Optional[int] = Field(default=None, foreign_key="users.id")
    updated_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


ACTIVE_PRINT_STATES = (
    PrintJobState.QUEUED,
    PrintJobState.UPLOADING,
    PrintJobState.STARTED,
    PrintJobState.PRINTING,
    PrintJobState.PAUSED,
)
# SQLModel persists this enum by name. SQLite needs the same literal predicate
# in the partial index and the reader to exclude completed history up front.
ACTIVE_PRINT_STATE_PREDICATE = text(
    "state IN (" + ", ".join(f"'{state.name}'" for state in ACTIVE_PRINT_STATES) + ")"
)
# A job awaiting an operator's release stays in the Printers page's working
# set whatever state it reached. Nearly every job needs no release, so once
# SQLite has statistics the full gate index looks as unselective as a
# printer's whole history. The reader repeats this literal for the partial index.
PENDING_RELEASE_PREDICATE = text(
    f"operator_gate_state = '{OperatorGateState.PENDING.name}'"
)
# Failures stay in the Printers page's attention count for as long as they are
# live, so counting them must not visit the rest of the history. The reader
# repeats this literal with the live scope so SQLite can use the partial index.
FAILED_PRINT_STATE_PREDICATE = text(f"state = '{PrintJobState.FAILED.name}'")
LIVE_FAILURE_PREDICATE = text(
    f"{FAILED_PRINT_STATE_PREDICATE.text} AND deleted_at IS NULL "
    "AND dedupe_absorbed_at IS NULL"
)
# Keep the error as a predicate: the Home poll needs unknown dispatches,
# while the full failure index serves the separate Fleet count.
LIVE_UNKNOWN_DISPATCH_PREDICATE = text(
    f"{LIVE_FAILURE_PREDICATE.text} AND error = '{DISPATCH_OUTCOME_UNKNOWN}'"
)
SCHEDULED_START_PREDICATE = text("state = 'QUEUED' AND scheduled_start_at IS NOT NULL")


class PrintJob(SQLModel, table=True):
    __tablename__ = "print_jobs"
    __table_args__ = (
        enum_check(
            "hold_reason", (FeedHoldReason, RestoreHoldReason, ScheduleHoldReason)
        ),
        enum_check("hold_reason_before_restore", (FeedHoldReason, ScheduleHoldReason)),
        enum_check("start_mode", StartMode),
        CheckConstraint(
            "(start_mode IS NULL) = (scheduled_start_at IS NULL)",
            name="start_mode_has_time",
        ),
        CheckConstraint(
            "(start_mode IS NOT NULL AND start_mode = 'cheapest')"
            " = (latest_start_at IS NOT NULL)",
            name="cheapest_has_latest_start",
        ),
        CheckConstraint(
            "latest_start_at IS NULL OR latest_start_at >= scheduled_start_at",
            name="start_before_latest",
        ),
        Index("ix_print_jobs_printer_history", "printer_id", "created_at"),
        Index("ix_print_jobs_model_history", "model_id", "created_at"),
        Index(
            "ix_print_jobs_fleet_history",
            "finished_at",
            "created_at",
            "id",
            sqlite_where=text("deleted_at IS NULL"),
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_print_jobs_printer_finished",
            "printer_id",
            "finished_at",
            "created_at",
            "id",
            sqlite_where=text("deleted_at IS NULL"),
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_print_jobs_active_queue",
            "deleted_at",
            "printer_id",
            sqlite_where=ACTIVE_PRINT_STATE_PREDICATE,
            postgresql_where=ACTIVE_PRINT_STATE_PREDICATE,
        ),
        Index(
            "ix_print_jobs_pending_release",
            "deleted_at",
            "printer_id",
            sqlite_where=PENDING_RELEASE_PREDICATE,
            postgresql_where=PENDING_RELEASE_PREDICATE,
        ),
        Index(
            "ix_print_jobs_deleted_history",
            "deleted_at",
            sqlite_where=text("deleted_at IS NOT NULL"),
            postgresql_where=text("deleted_at IS NOT NULL"),
        ),
        # Like deleted history, absorbed rows stay findable. A full index would
        # also serve the live scope's "IS NULL", which matches nearly every
        # row, and SQLite without planner statistics rates it as selective as
        # the active queue's index, so live reads could walk the whole history.
        Index(
            "ix_print_jobs_absorbed_history",
            "dedupe_absorbed_at",
            sqlite_where=text("dedupe_absorbed_at IS NOT NULL"),
            postgresql_where=text("dedupe_absorbed_at IS NOT NULL"),
        ),
        # Every column the count reads is in the index, so the count never
        # visits a print_jobs row; the predicate keeps the index to failures.
        Index(
            "ix_print_jobs_live_failures",
            "state",
            "deleted_at",
            "dedupe_absorbed_at",
            "printer_id",
            sqlite_where=LIVE_FAILURE_PREDICATE,
            postgresql_where=LIVE_FAILURE_PREDICATE,
        ),
        Index(
            "ix_print_jobs_live_unknown_dispatch",
            "state",
            "deleted_at",
            "dedupe_absorbed_at",
            "id",
            sqlite_where=LIVE_UNKNOWN_DISPATCH_PREDICATE,
            postgresql_where=LIVE_UNKNOWN_DISPATCH_PREDICATE,
        ),
        Index(
            "ix_print_jobs_scheduled_start",
            "scheduled_start_at",
            sqlite_where=SCHEDULED_START_PREDICATE,
            postgresql_where=SCHEDULED_START_PREDICATE,
        ),
        UniqueConstraint("batch_id", "copy_index", name="uq_print_jobs_batch_copy"),
        Index("uq_print_jobs_enqueue_request_key", "enqueue_request_key", unique=True),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    # Null when the job was logged against an ad-hoc printer that isn't
    # registered in the vault; `printer_name` then carries the free-text label.
    printer_id: Optional[int] = Field(default=None, foreign_key="printers.id")
    printer_name: Optional[str] = Field(default=None, max_length=128)
    file_id: int = Field(foreign_key="files.id", index=True)
    model_id: int = Field(foreign_key="models.id")
    batch_id: Optional[int] = Field(
        default=None, foreign_key="print_batches.id", index=True
    )
    copy_index: Optional[int] = None

    # As uploaded, or as a printer reported a job it started itself.
    remote_filename: str = Field(max_length=4096)
    state: PrintJobState = Field(default=PrintJobState.QUEUED, index=True)
    progress: float = Field(default=0.0)  # 0.0–1.0
    error: Optional[str] = Field(default=None, max_length=1024)
    routing_strategy: RoutingStrategy = Field(
        default=RoutingStrategy.MANUAL,
        sa_column=Column(
            SAEnum(RoutingStrategy), nullable=False, server_default="MANUAL", index=True
        ),
    )
    queue_position: int = Field(
        default=0,
        sa_column=Column(Integer, nullable=False, server_default="0", index=True),
    )
    priority: JobPriority = Field(
        default=JobPriority.NORMAL,
        sa_column=Column(
            SAEnum(JobPriority), nullable=False, server_default="NORMAL", index=True
        ),
    )
    target_group: Optional[str] = Field(default=None, max_length=128, index=True)
    compatibility_policy: CompatibilityPolicy = Field(
        default=CompatibilityPolicy.SAFE,
        sa_column=Column(
            SAEnum(CompatibilityPolicy),
            nullable=False,
            server_default="SAFE",
            index=True,
        ),
    )
    material_override_by: Optional[int] = Field(default=None, foreign_key="users.id")
    material_override_at: Optional[NaiveDatetime] = None
    operator_gate_state: OperatorGateState = Field(
        default=OperatorGateState.NOT_REQUIRED,
        sa_column=Column(
            SAEnum(OperatorGateState),
            nullable=False,
            server_default="NOT_REQUIRED",
            index=True,
        ),
    )
    operator_decided_by: Optional[int] = Field(default=None, foreign_key="users.id")
    operator_decided_at: Optional[NaiveDatetime] = None
    # The provider's identifier for this run (a Bambu task or subtask ID, a
    # Moonraker history job, a PrusaLink job counter, a Centauri TaskId) and
    # the run's start on the printer's own clock. Together they tell two runs
    # of one file apart; neither is unique on its own, because providers reuse
    # or wrap their IDs.
    provider_job_id: Optional[str] = Field(default=None, max_length=255, index=True)
    provider_started_at: Optional[NaiveDatetime] = None
    blocked_reason: Optional[str] = Field(default=None, max_length=255)
    hold_reason: FeedHoldReason | RestoreHoldReason | ScheduleHoldReason | None = Field(
        default=None,
        sa_column=Column(
            EnumText((FeedHoldReason, RestoreHoldReason, ScheduleHoldReason)),
            nullable=True,
        ),
    )
    hold_reason_before_restore: FeedHoldReason | ScheduleHoldReason | None = Field(
        default=None,
        sa_column=Column(EnumText((FeedHoldReason, ScheduleHoldReason)), nullable=True),
    )
    start_mode: StartMode | None = Field(
        default=None,
        sa_column=Column(EnumText(StartMode), nullable=True),
        description="Null starts as soon as a printer is free.",
    )
    scheduled_start_at: NaiveDatetime | None = Field(
        default=None, description="The dispatcher leaves the job alone before this."
    )
    latest_start_at: NaiveDatetime | None = Field(
        default=None, description="The last start accepted for the cheapest mode."
    )
    dispatch_claimed_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    # Durable command boundary survives lease release and worker reconnects.
    start_requested_at: NaiveDatetime | None = None
    start_confirmed_at: NaiveDatetime | None = None
    last_run_before_start: dict | None = Field(
        default=None,
        sa_column=Column(JSON(none_as_null=True), nullable=True),
        description=(
            "The newest run the printer knew of just before this start was sent "
            "(printstash_core.printers.LastRun); null when it did not say."
        ),
    )
    dispatch_attempts: int = Field(
        default=0, sa_column=Column(Integer, nullable=False, server_default="0")
    )
    retryable: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="0", index=True),
    )
    requested_by: Optional[int] = Field(
        default=None, foreign_key="users.id", index=True
    )
    enqueue_request_key: str | None = Field(default=None, max_length=64)
    enqueue_request_fingerprint: str | None = Field(default=None, max_length=64)

    # Where the attempt was recorded from: "vault" (dispatched by PrintStash),
    # "external" (seen live on a printer), "printer_history" (read back from
    # the printer's own history) or "manual" (logged by a person).
    source: str = Field(default="vault", max_length=16)

    # Provider-side identity and evidence for prints started outside PrintStash.
    # These fields intentionally describe what the printer reported; they do
    # not pretend that slicer settings absent from MQTT can be reconstructed.
    external_display_name: Optional[str] = Field(default=None, max_length=512)
    external_task_id: Optional[str] = Field(default=None, max_length=255, index=True)
    external_subtask_id: Optional[str] = Field(default=None, max_length=255)
    external_project_id: Optional[str] = Field(default=None, max_length=255)
    external_profile_id: Optional[str] = Field(default=None, max_length=255)
    external_gcode_file: Optional[str] = Field(default=None, max_length=1024)
    external_plate_index: Optional[int] = None
    plate_index: int | None = None
    external_current_layer: Optional[int] = None
    external_total_layers: Optional[int] = None
    external_nozzle_diameter: Optional[float] = None
    artifact_evidence: str = Field(default="vault", max_length=32, index=True)
    artifact_capture_error: Optional[str] = Field(default=None, max_length=1024)
    # Stable, actionable capture outcome. ``artifact_capture_error`` remains
    # as the legacy short detail for existing clients; these fields separate a
    # machine-readable code from an operator-facing message.
    artifact_capture_error_code: Optional[str] = Field(default=None, max_length=128)
    artifact_capture_error_message: Optional[str] = Field(default=None, max_length=1024)

    # Rows absorbed by the Bambu identity repair remain for audit/rollback and
    # are excluded by the live() scope. The survivor is intentionally the
    # earliest row in the identity group.
    dedupe_absorbed_at: Optional[NaiveDatetime] = None
    dedupe_survivor_id: Optional[int] = Field(default=None, index=True)

    # Measured outcome, captured from Moonraker when the print finishes.
    # filament in mm (raw from print_stats) and grams (derived when a matching
    # filament profile is known); duration in seconds. Null when unknown
    # (e.g. Bambu, which does not report live filament consumption).
    filament_used_mm: Optional[float] = None
    filament_used_g: Optional[float] = None
    actual_duration_s: Optional[int] = None
    printer_file_size: int | None = Field(
        default=None,
        index=True,
        description=(
            "The size in bytes of the file on the printer; null when it did not say."
        ),
    )
    printer_file_seconds: int | None = Field(
        default=None,
        index=True,
        description="The print time the printer read in its file; null if unknown.",
    )
    printer_file_filament_mm: float | None = Field(
        default=None,
        description="The filament the printer read in its file; null if unknown.",
    )
    # Measured by an energy sensor the printer host tracks per job (Moonraker
    # ``[sensor]`` history fields). Null when no sensor reported it.
    energy_kwh: Optional[float] = None

    # Resolved once at completion (`filament_cost_for_job`) and frozen from
    # then on — editing a filament profile's price afterwards does not
    # change historical cost. Populated by every write path that marks a job
    # COMPLETED; backfilled for pre-existing rows by migration 175be54ef975.
    cost: Optional[float] = None
    filament_g_effective: Optional[float] = None
    production_rates: dict | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True), nullable=True)
    )
    production_cost: dict | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True), nullable=True)
    )

    # Spoolman spool this print consumed, selected when starting/logging the
    # job. A soft reference (Spoolman owns the spool table) — not an FK. The
    # cached label keeps history readable if the spool is later renamed/archived
    # in Spoolman. On measured completion, this spool is decremented by
    # filament_used_g (when Spoolman write-back is enabled).
    # Verified inventory generation captured with the plan. Historical and
    # automatically inferred numeric IDs can remain useful without one.
    spool_selection_target: str | None = Field(default=None, max_length=70)
    spool_id: Optional[int] = Field(default=None, index=True)
    spool_name: Optional[str] = Field(default=None, max_length=256)
    # The Spoolman filament (type) the selected spool belongs to. Lets a print
    # resolve its synced FilamentProfile for exact cost and density/diameter,
    # without a live Spoolman call at the finishing tick.
    spool_filament_id: Optional[int] = Field(default=None, index=True)

    deleted_at: Optional[NaiveDatetime] = Field(default=None)
    deleted_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_by: Optional[int] = Field(default=None, foreign_key="users.id")
    updated_by: Optional[int] = Field(default=None, foreign_key="users.id")
    started_at: Optional[NaiveDatetime] = None
    finished_at: Optional[NaiveDatetime] = None
    start_time_known: bool = Field(
        default=False, sa_column=Column(Boolean, nullable=False, server_default="0")
    )
    finish_time_known: bool = Field(
        default=False, sa_column=Column(Boolean, nullable=False, server_default="0")
    )
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)

    @property
    def elapsed_known(self) -> bool:
        """Whether the time from start to finish is how long the print took.

        Each flag tells that its time is when the print really began or ended, not
        when PrintStash heard of it. It is written together with that time. One
        report that set both times measured nothing.
        """
        return (
            self.start_time_known
            and self.finish_time_known
            and self.started_at is not None
            and self.finished_at is not None
            and ensure_utc(self.finished_at) > ensure_utc(self.started_at)
        )


class PrinterHistorySync(SQLModel, table=True):
    """How far PrintStash has read a printer's own print history.

    ``requested_at`` is the intent: the printer reconnected or finished a
    print, so its history may hold runs PrintStash has not recorded.
    ``attempted_at`` is when the last read began. It is empty while a printer that
    waits for its bed to be released has a mark no read has answered yet.
    ``synced_at`` is when the last read that reached the end began.
    ``cursor`` is the printer-clock start of the newest run read, so the next
    read continues after it. ``cursor_run_id`` distinguishes runs when the
    clock rounds more than one start to the same microsecond.
    ``printer_total_runs`` is the printer's own
    lifetime count of runs, when it keeps one.
    """

    __tablename__ = "printer_history_syncs"

    printer_id: int = Field(
        primary_key=True, foreign_key="printers.id", ondelete="CASCADE"
    )
    requested_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    attempted_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    synced_at: Optional[NaiveDatetime] = None
    cursor: Optional[NaiveDatetime] = None
    cursor_run_id: str | None = Field(default=None, max_length=255)
    printer_total_runs: Optional[int] = None
    last_error: Optional[str] = Field(default=None, max_length=255)


class PrintFailure(SQLModel, table=True):
    """One explicit failure classification for a print job."""

    __tablename__ = "print_failures"
    __table_args__ = (enum_check("category", FailureCategory),)

    job_id: int = Field(
        primary_key=True, foreign_key="print_jobs.id", ondelete="CASCADE"
    )
    category: FailureCategory = Field(
        sa_column=Column(EnumText(FailureCategory), nullable=False)
    )


class PrinterDispatchLease(SQLModel, table=True):
    """The exclusive right to attempt a start or transfer on one printer."""

    __tablename__ = "printer_dispatch_leases"

    printer_id: int = Field(primary_key=True, foreign_key="printers.id")
    job_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("print_jobs.id"), nullable=False, unique=True
        )
    )
    acquired_at: NaiveDatetime = Field(default_factory=utcnow)


class PrintDispatchResolution(SQLModel, table=True):
    __tablename__ = "print_dispatch_resolutions"
    __table_args__ = (enum_check("resolution", DispatchResolution),)

    job_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("print_jobs.id", ondelete="CASCADE"), primary_key=True
        )
    )
    resolution: DispatchResolution = Field(
        sa_column=Column(EnumText(DispatchResolution), nullable=False)
    )
    resolved_by: int | None = Field(default=None, foreign_key="users.id")
    resolved_at: NaiveDatetime = Field(default_factory=utcnow, primary_key=True)


class PrintDispatchFailure(SQLModel, table=True):
    """A start that failed before any print began, kept when the job is retried."""

    __tablename__ = "print_dispatch_failures"

    id: int | None = Field(default=None, primary_key=True)
    job_id: int = Field(foreign_key="print_jobs.id", ondelete="CASCADE", index=True)
    printer_id: int | None = Field(
        default=None, foreign_key="printers.id", ondelete="SET NULL", index=True
    )
    printer_name: str | None = Field(default=None, max_length=128)
    error: str | None = Field(default=None, max_length=1024)
    failed_at: NaiveDatetime


class PrintJobFeedAssignment(SQLModel, table=True):
    __tablename__ = "print_job_feed_assignments"

    job_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("print_jobs.id", ondelete="CASCADE"), primary_key=True
        )
    )
    filament_index: int = Field(primary_key=True)
    slot_key: str = Field(max_length=64)
    expected_material: str = Field(max_length=128)
    expected_color: str = Field(max_length=7)
    expected_tray_uuid: str | None = Field(default=None, max_length=128)
    initial_remain_percent: float | None = None
    printer_estimated_usage_pct_points: float | None = None
    spool_replaced: bool = False
    assigned_by: int = Field(foreign_key="users.id")
    assigned_at: NaiveDatetime = Field(default_factory=utcnow)


class PrintJobFeedChange(SQLModel, table=True):
    """A tray nobody chose that began to feed a print, and where in the print."""

    __tablename__ = "print_job_feed_changes"
    __table_args__ = (
        enum_check("kind", FeedChangeKind),
        CheckConstraint(
            "(kind = 'takeover') = (from_slot IS NOT NULL)", name="takeover_source"
        ),
    )

    job_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("print_jobs.id", ondelete="CASCADE"), primary_key=True
        )
    )
    sequence: int = Field(primary_key=True)
    kind: FeedChangeKind = Field(
        sa_column=Column(EnumText(FeedChangeKind), nullable=False)
    )
    from_slot: str | None = Field(default=None, max_length=64)
    to_slot: str = Field(max_length=64)
    progress: float
    layer: int
    observed_at: NaiveDatetime = Field(default_factory=utcnow)


class PrintJobStartOption(SQLModel, table=True):
    """One option a person decided for a start. The printer decides the rest."""

    __tablename__ = "print_job_start_options"
    __table_args__ = (enum_check("option", StartOption),)

    job_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("print_jobs.id", ondelete="CASCADE"), primary_key=True
        )
    )
    option: StartOption = Field(
        sa_column=Column(EnumText(StartOption), primary_key=True)
    )
    enabled: bool


class PrintJobSpool(SQLModel, table=True):
    """One spool in a print attempt's plan or in its printer report.

    A planned row may name the G-code tool it feeds (``tool_index``), or no
    tool when the operator chose one spool for the whole print. A reported
    row carries the provider that tracked it and never a tool: Moonraker's
    ``spool_ids`` history is a flat list. ``spool_name`` and
    ``spool_filament_id`` are snapshots so history stays readable after the
    spool is renamed, archived or removed from the inventory.
    ``app.modules.printing.print_spools`` is the only writer.
    """

    __tablename__ = "print_job_spools"
    __table_args__ = (
        enum_check("role", PrintSpoolRole),
        CheckConstraint("spool_id > 0", name="spool_id_positive"),
        CheckConstraint(
            "tool_index IS NULL OR tool_index >= 0", name="tool_index_non_negative"
        ),
        CheckConstraint(
            "(role = 'planned' AND provider IS NULL)"
            " OR (role = 'reported' AND provider IS NOT NULL AND tool_index IS NULL)",
            name="role_fields",
        ),
        Index(
            "uq_print_job_spools_planned_tool",
            "print_job_id",
            "tool_index",
            unique=True,
            sqlite_where=text("role = 'planned'"),
            postgresql_where=text("role = 'planned'"),
        ),
        Index(
            "uq_print_job_spools_reported_spool",
            "print_job_id",
            "provider",
            "spool_id",
            unique=True,
            sqlite_where=text("role = 'reported'"),
            postgresql_where=text("role = 'reported'"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    print_job_id: int = Field(
        foreign_key="print_jobs.id", ondelete="CASCADE", index=True
    )
    role: PrintSpoolRole = Field(
        sa_column=Column(EnumText(PrintSpoolRole), nullable=False)
    )
    tool_index: Optional[int] = None
    provider: Optional[str] = Field(default=None, max_length=64)
    spool_id: int
    spool_name: Optional[str] = Field(default=None, max_length=256)
    spool_filament_id: Optional[int] = None


class PrinterMaintenanceWindow(SQLModel, table=True):
    __tablename__ = "printer_maintenance_windows"

    id: Optional[int] = Field(default=None, primary_key=True)
    printer_id: int = Field(foreign_key="printers.id", index=True)
    starts_at: NaiveDatetime = Field(index=True)
    ends_at: NaiveDatetime = Field(index=True)
    reason: Optional[str] = Field(default=None, max_length=512)
    deleted_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    deleted_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_by: Optional[int] = Field(default=None, foreign_key="users.id")
    updated_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class PrinterMaintenanceLog(SQLModel, table=True):
    __tablename__ = "printer_maintenance_logs"

    id: Optional[int] = Field(default=None, primary_key=True)
    printer_id: int = Field(foreign_key="printers.id", index=True)
    performed_at: NaiveDatetime = Field(default_factory=utcnow, index=True)
    category: str = Field(max_length=64, index=True)
    note: Optional[str] = Field(default=None, max_length=4096)
    counter_value: Optional[float] = None
    counter_unit: Optional[str] = Field(default=None, max_length=32)
    deleted_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    deleted_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_by: Optional[int] = Field(default=None, foreign_key="users.id")
    updated_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class PrinterFile(SQLModel, table=True):
    __tablename__ = "printer_files"

    id: Optional[int] = Field(default=None, primary_key=True)
    printer_id: int = Field(foreign_key="printers.id", index=True)
    file_id: Optional[int] = Field(default=None, foreign_key="files.id", index=True)

    plate_index: int | None = None
    # A printer reports its own folder tree (Moonraker lists subdirectories),
    # bounded only by the printer's PATH_MAX.
    remote_filename: str = Field(max_length=4096)
    size_bytes: Optional[int] = None
    sha256: Optional[str] = Field(default=None, max_length=64, index=True)
    matched_by: str = Field(default="external", max_length=32, index=True)
    modified_at: Optional[NaiveDatetime] = None
    last_seen_at: NaiveDatetime = Field(default_factory=utcnow, index=True)
    missing_since: Optional[NaiveDatetime] = Field(default=None, index=True)
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)

    @property
    def name_on_storage(self) -> str:
        """A storage-qualified path includes the discovered mount as its first segment."""
        if self.remote_filename.startswith("/"):
            return self.remote_filename.split("/", 2)[2]
        return self.remote_filename


class MultipartBuild(SQLModel, table=True):
    """A frozen set of manufacturing requirements, independent of its composition."""

    __tablename__ = "multipart_builds"
    id: int | None = Field(default=None, primary_key=True)
    multipart_model_id: int | None = Field(
        default=None, foreign_key="multipart_models.id", ondelete="SET NULL"
    )
    composition_name: str = Field(max_length=255)
    # Historical permission boundary: deleting the collection must never turn
    # private manufacturing history into an uncollected, globally readable row.
    collection_id: int | None = Field(default=None, index=True)
    name: str = Field(max_length=255)
    object_quantity: int = Field(default=1)
    version: int = Field(default=0)
    archived_at: NaiveDatetime | None = Field(default=None)
    created_by: int | None = Field(
        default=None, foreign_key="users.id", ondelete="SET NULL"
    )
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class MultipartBuildPart(SQLModel, table=True):
    __tablename__ = "multipart_build_parts"
    id: int | None = Field(default=None, primary_key=True)
    build_id: int = Field(
        foreign_key="multipart_builds.id", ondelete="CASCADE", index=True
    )
    name: str = Field(max_length=128)
    sort_order: int = Field(default=0)
    quantity: int
    required_units: int
    # Choice IDs and Model IDs are historical values, not cascading ownership.
    choices_json: str = Field(sa_column=Column(Text, nullable=False))
    selected_model_id: int | None = Field(default=None)
    selected_choice_id: int | None = Field(default=None)
    revision_id: int | None = Field(default=None)
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class MultipartBuildPartPlan(SQLModel, table=True):
    """How a person decided to print what a part still needs.

    ``remaining_units`` and ``revision_id`` are what the decision was made
    against, so a later reader can tell that it no longer matches. A manual
    plan whose printer is gone keeps its strategy: it needs another printer,
    never automatic routing.
    """

    __tablename__ = "multipart_build_part_plans"
    __table_args__ = (
        enum_check("routing_strategy", RoutingStrategy),
        CheckConstraint("units_per_job > 0", name="units_per_job_positive"),
        CheckConstraint("job_count > 0", name="job_count_positive"),
        CheckConstraint("remaining_units >= 0", name="remaining_units_not_negative"),
        CheckConstraint(
            "target_group IS NULL OR (routing_strategy = "
            f"'{RoutingStrategy.LEAST_BUSY.value}' AND trim(target_group) <> '')",
            name="target_group_routes_by_load",
        ),
    )
    part_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("multipart_build_parts.id", ondelete="CASCADE"),
            primary_key=True,
            autoincrement=False,
        )
    )
    units_per_job: int
    job_count: int
    remaining_units: int
    revision_id: int
    routing_strategy: RoutingStrategy = Field(
        sa_column=Column(EnumText(RoutingStrategy), nullable=False)
    )
    printer_id: int | None = Field(
        default=None, foreign_key="printers.id", ondelete="SET NULL", index=True
    )
    target_group: str | None = Field(default=None, max_length=128)
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class MultipartBuildAttempt(SQLModel, table=True):
    __tablename__ = "multipart_build_attempts"
    __table_args__ = (
        UniqueConstraint("job_id", name="uq_multipart_build_attempt_job"),
    )
    id: int | None = Field(default=None, primary_key=True)
    part_id: int = Field(
        foreign_key="multipart_build_parts.id", ondelete="CASCADE", index=True
    )
    job_id: int | None = Field(
        default=None, foreign_key="print_jobs.id", ondelete="SET NULL"
    )
    historical_job_id: int
    model_id: int
    revision_id: int
    planned_units: int
    valid_units: int | None = Field(default=None)
    version: int = Field(default=0)
    confirmed_by: int | None = Field(
        default=None, foreign_key="users.id", ondelete="SET NULL"
    )
    confirmed_at: NaiveDatetime | None = Field(default=None)
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class MultipartBuildConfirmation(SQLModel, table=True):
    """Durable idempotency receipts survive subsequent result corrections."""

    __tablename__ = "multipart_build_confirmations"
    __table_args__ = (
        UniqueConstraint(
            "attempt_id", "idempotency_key", name="uq_build_confirmation_key"
        ),
    )
    id: int | None = Field(default=None, primary_key=True)
    attempt_id: int = Field(
        foreign_key="multipart_build_attempts.id", ondelete="CASCADE", index=True
    )
    idempotency_key: str = Field(max_length=128)
    requested_version: int
    valid_units: int
    created_at: NaiveDatetime = Field(default_factory=utcnow)


class PrinterObservation(SQLModel, table=True):
    """Last live frame for readers outside the provider connection."""

    __tablename__ = "printer_observations"
    __audit_exclude__: ClassVar[bool] = True

    printer_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("printers.id", ondelete="CASCADE"), primary_key=True
        )
    )
    edit_epoch: str = Field(max_length=64)
    edit_version: int = Field(sa_column=Column(BigInteger, nullable=False))
    observed_at: NaiveDatetime
    snapshot: dict = Field(sa_column=Column(JSON, nullable=False))
    active_print: Optional[dict] = Field(default=None, sa_column=Column(JSON))
