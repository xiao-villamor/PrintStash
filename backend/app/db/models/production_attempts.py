"""Durable physical executions of a mutable PrintJob."""

from enum import StrEnum

from pydantic import NaiveDatetime
from sqlalchemy import JSON, CheckConstraint, Column, Index, UniqueConstraint, text
from sqlmodel import Field, SQLModel

from app.core.time import utcnow
from app.db.enum_columns import EnumText, enum_check
from app.db.models.types import PrinterProvider, PrintJobState

ACTIVE = frozenset(
    {PrintJobState.STARTED, PrintJobState.PRINTING, PrintJobState.PAUSED}
)
TERMINAL = frozenset(
    {PrintJobState.COMPLETED, PrintJobState.CANCELLED, PrintJobState.FAILED}
)


class ProductionAttemptSource(StrEnum):
    VAULT = "vault"
    EXTERNAL = "external"
    PRINTER_HISTORY = "printer_history"
    MANUAL = "manual"


class AttemptEnergySource(StrEnum):
    PROVIDER_HISTORY = "provider_history"


class MaterialExtractionState(StrEnum):
    PENDING = "pending"
    READY = "ready"
    REVIEW = "review"


_CURRENT = text("is_current")
MATERIAL_PENDING = text("material_extraction_state = 'pending'")
_EXTERNAL_IDENTITY = text(
    "provider_job_id IS NOT NULL AND provider_started_at IS NOT NULL"
)


class ProductionAttempt(SQLModel, table=True):
    __tablename__ = "production_attempts"  # type: ignore[assignment]
    __table_args__ = (
        UniqueConstraint(
            "job_id", "ordinal", name="uq_production_attempts_job_ordinal"
        ),
        Index(
            "uq_production_attempts_current_job",
            "job_id",
            unique=True,
            sqlite_where=_CURRENT,
            postgresql_where=_CURRENT,
        ),
        Index(
            "uq_production_attempts_provider_run",
            "printer_id",
            "provider",
            "provider_job_id",
            "provider_started_at",
            unique=True,
            sqlite_where=_EXTERNAL_IDENTITY,
            postgresql_where=_EXTERNAL_IDENTITY,
        ),
        Index(
            "ix_production_attempts_printer_finished",
            "printer_id",
            "finished_at",
        ),
        Index(
            "ix_production_attempts_pending_material",
            "file_id",
            "id",
            sqlite_where=MATERIAL_PENDING,
            postgresql_where=MATERIAL_PENDING,
        ),
        CheckConstraint("ordinal > 0", name="ordinal_positive"),
        CheckConstraint(
            "job_id IS NULL OR job_id = historical_job_id", name="job_identity"
        ),
        CheckConstraint(
            "state NOT IN ('queued', 'uploading')",
            name="physical_state",
        ),
        CheckConstraint(
            "started_at IS NULL OR finished_at IS NULL OR started_at <= finished_at",
            name="ordered_window",
        ),
        CheckConstraint(
            "energy_source IS NULL OR energy_kwh IS NOT NULL", name="energy_evidence"
        ),
        CheckConstraint(
            "material_extraction_state NOT IN ('pending', 'ready')"
            " OR material_revision_sha256 IS NOT NULL",
            name="material_revision_evidence",
        ),
        enum_check("state", PrintJobState),
        enum_check("source", ProductionAttemptSource),
        enum_check("provider", PrinterProvider),
        enum_check("energy_source", AttemptEnergySource),
        enum_check("material_extraction_state", MaterialExtractionState),
    )

    id: int | None = Field(default=None, primary_key=True)
    job_id: int | None = Field(
        default=None, foreign_key="print_jobs.id", ondelete="SET NULL"
    )
    historical_job_id: int = Field(index=True)
    ordinal: int
    # True while the PrintJob still represents this execution. A retry clears
    # this flag before the same PrintJob can supply another execution.
    is_current: bool = True
    printer_id: int | None = Field(
        default=None, foreign_key="printers.id", ondelete="SET NULL"
    )
    provider: PrinterProvider | None = Field(
        default=None, sa_column=Column(EnumText(PrinterProvider), nullable=True)
    )
    file_id: int
    model_id: int
    remote_filename: str = Field(max_length=4096)
    plate_index: int | None = None
    source: ProductionAttemptSource = Field(
        sa_column=Column(EnumText(ProductionAttemptSource), nullable=False)
    )
    state: PrintJobState = Field(
        sa_column=Column(EnumText(PrintJobState), nullable=False)
    )

    # UTC, with provider times retained independently from the server's view.
    started_at: NaiveDatetime | None = None
    finished_at: NaiveDatetime | None = None
    observed_started_at: NaiveDatetime | None = None
    observed_finished_at: NaiveDatetime | None = None
    provider_started_at: NaiveDatetime | None = None
    provider_finished_at: NaiveDatetime | None = None
    elapsed_known: bool | None = Field(
        default=None,
        description="Whether finished_at - started_at is how long it printed. Attempts"
        " recorded before this was kept have no answer and keep their costs.",
    )
    provider_job_id: str | None = Field(default=None, max_length=255)
    external_task_id: str | None = Field(default=None, max_length=255)
    external_subtask_id: str | None = Field(default=None, max_length=255)
    external_project_id: str | None = Field(default=None, max_length=255)
    created_at: NaiveDatetime = Field(default_factory=utcnow)

    progress: float
    error: str | None = Field(default=None, max_length=1024)
    actual_duration_s: int | None = None
    filament_used_mm: float | None = None
    filament_used_g: float | None = None
    filament_g_effective: float | None = None
    energy_kwh: float | None = None
    provider_energy_kwh: float | None = None
    energy_fields: list[dict] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    # Existing values without provenance stay readable as raw energy.
    energy_source: AttemptEnergySource | None = Field(
        default=None, sa_column=Column(EnumText(AttemptEnergySource), nullable=True)
    )
    cost: float | None = None
    material_evidence: dict | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True), nullable=True)
    )
    # File IDs can survive replacement of their source bytes. Historical
    # attempts with no original source snapshot stay outside reconciliation.
    material_revision_sha256: str | None = Field(default=None, max_length=64)
    material_extraction_state: MaterialExtractionState | None = Field(
        default=None,
        sa_column=Column(EnumText(MaterialExtractionState), nullable=True),
    )
    gcode_material_evidence: dict | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True), nullable=True)
    )
    production_rates: dict | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True), nullable=True)
    )
    production_cost: dict | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True), nullable=True)
    )
