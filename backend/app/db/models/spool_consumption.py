"""Durable receipts for observed PrintStash spool consumption."""

from enum import StrEnum

from pydantic import NaiveDatetime
from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Column,
    Index,
    UniqueConstraint,
    text,
)
from sqlmodel import Field

from app.core.time import utcnow
from app.db.enum_columns import EnumText, enum_check
from app.db.models.base import SQLModel


class SpoolConsumptionState(StrEnum):
    OBSERVING = "observing"
    APPLIED = "applied"
    NEEDS_REVIEW = "needs_review"
    RECONCILED = "reconciled"


class SpoolConsumptionReason(StrEnum):
    NATIVE_ACTIVE = "native_active"
    NATIVE_PENDING = "native_pending"
    NATIVE_TARGET_UNVERIFIED = "native_target_unverified"
    NATIVE_INACTIVE = "native_inactive"
    NATIVE_OFFLINE = "native_offline"
    SPOOL_MISMATCH = "spool_mismatch"
    NOT_CONFIGURED = "not_configured"
    CONFIGURATION_CHANGED = "configuration_changed"
    INTEGRATION_DISABLED = "integration_disabled"
    WRITE_DISABLED = "write_disabled"
    PROVIDER_UNSUPPORTED = "provider_unsupported"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_PERMISSION_DENIED = "provider_permission_denied"
    PROVIDER_TIMEOUT = "provider_timeout"
    EVIDENCE_INCOMPLETE = "evidence_incomplete"
    CONTROLLER_IDENTITY_UNAVAILABLE = "controller_identity_unavailable"
    SPOOL_SELECTION_UNVERIFIED = "spool_selection_unverified"
    SPOOL_SELECTION_TARGET_CHANGED = "spool_selection_target_changed"
    ATTEMPT_UNVERIFIED = "attempt_unverified"
    ATTEMPT_IDENTITY_COLLISION = "attempt_identity_collision"
    SPOOL_NOT_CHOSEN = "spool_not_chosen"
    INTERRUPTED_BEFORE_DISPATCH = "interrupted_before_dispatch"
    DISPATCH_OUTCOME_UNKNOWN = "dispatch_outcome_unknown"
    APPLIED = "applied"


class SpoolConsumptionResolution(StrEnum):
    ALREADY_ACCOUNTED = "already_accounted"
    ADJUSTED_EXTERNALLY = "adjusted_externally"
    NO_ADJUSTMENT_NEEDED = "no_adjustment_needed"


class SpoolConsumptionBasis(StrEnum):
    """What the grams of a receipt come from."""

    MEASURED = "measured"
    """The length the printer reported for the run. One receipt covers the print."""
    ESTIMATED = "estimated"
    """The slicer's weight, for a printer that measures nothing. One per spool.

    It belongs to one execution of its job. ``fed_spans`` keeps the planned grams
    of each filament with the layers this spool fed, until its grams are worked
    out from the toolpath. ``feed_key`` names a tray nobody chose for the print.
    Its spool is unknown until a person says which one was in it.
    """


class SpoolConsumptionReceipt(SQLModel, table=True):
    __tablename__ = "spool_consumption_receipts"
    __table_args__ = (
        enum_check("state", SpoolConsumptionState),
        enum_check("reason", SpoolConsumptionReason),
        enum_check("resolution", SpoolConsumptionResolution),
        enum_check("basis", SpoolConsumptionBasis),
        Index(
            "uq_spool_consumption_measured_job",
            "print_job_ref",
            unique=True,
            sqlite_where=text("basis = 'measured'"),
            postgresql_where=text("basis = 'measured'"),
        ),
        Index(
            "uq_spool_consumption_estimate",
            "production_attempt_id",
            "spool_id",
            unique=True,
            sqlite_where=text("feed_key IS NULL"),
            postgresql_where=text("feed_key IS NULL"),
        ),
        UniqueConstraint(
            "production_attempt_id", "feed_key", name="uq_spool_consumption_feed"
        ),
        UniqueConstraint("physical_key", name="uq_spool_consumption_physical_key"),
        CheckConstraint("spool_id > 0", name="spool_positive"),
        CheckConstraint(
            "basis = 'estimated' OR (feed_key IS NULL AND fed_spans IS NULL)",
            name="estimated_feed",
        ),
        CheckConstraint(
            "(spool_id IS NOT NULL AND reason <> 'spool_not_chosen')"
            " OR (spool_id IS NULL AND feed_key IS NOT NULL"
            " AND state <> 'applied' AND dispatch_started_at IS NULL)",
            name="spool_known",
        ),
        CheckConstraint("grams IS NULL OR grams > 0", name="grams_positive"),
        CheckConstraint(
            "(observed_diameter_mm IS NULL AND observed_density_g_cm3 IS NULL)"
            " OR (observed_diameter_mm IS NOT NULL AND observed_density_g_cm3 IS NOT NULL"
            " AND observed_diameter_mm > 0 AND observed_diameter_mm <= 1.7976931348623157e308"
            " AND observed_density_g_cm3 > 0 AND observed_density_g_cm3 <= 1.7976931348623157e308)",
            name="measurement_basis",
        ),
        CheckConstraint(
            "(state = 'observing' AND grams IS NULL AND finished_at IS NULL)"
            " OR (state <> 'observing' AND grams IS NOT NULL AND finished_at IS NOT NULL)",
            name="observation_lifecycle",
        ),
        CheckConstraint(
            "(state = 'reconciled' AND resolution IS NOT NULL AND resolved_at IS NOT NULL)"
            " OR (state <> 'reconciled' AND resolution IS NULL AND resolved_at IS NULL)",
            name="resolution_lifecycle",
        ),
        Index("ix_spool_consumption_finished", "finished_at", "id"),
        Index("ix_spool_consumption_state_finished", "state", "finished_at", "id"),
        Index(
            "ix_spool_consumption_printer_finished", "printer_id", "finished_at", "id"
        ),
        Index(
            "ix_spool_consumption_printer_state_finished",
            "printer_id",
            "state",
            "finished_at",
            "id",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    # Live link becomes null on purge. Historical IDs and the physical claim
    # survive so a later import cannot erase audit evidence or regain authority.
    print_job_ref: int | None = Field(
        default=None, foreign_key="print_jobs.id", ondelete="SET NULL"
    )
    print_job_id: int
    basis: SpoolConsumptionBasis = Field(
        default=SpoolConsumptionBasis.MEASURED,
        sa_column=Column(
            EnumText(SpoolConsumptionBasis),
            nullable=False,
            server_default=SpoolConsumptionBasis.MEASURED.value,
        ),
    )
    production_attempt_id: int | None = Field(
        default=None, foreign_key="production_attempts.id", ondelete="SET NULL"
    )
    feed_key: str | None = Field(default=None, max_length=64)
    fed_spans: list[dict[str, float | None]] | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True), nullable=True)
    )
    printer_id: int
    printer_name: str = Field(max_length=128)
    spool_id: int | None = None
    grams: float | None = None
    observed_diameter_mm: float | None = None
    observed_density_g_cm3: float | None = None
    state: SpoolConsumptionState = Field(
        sa_column=Column(EnumText(SpoolConsumptionState), nullable=False)
    )
    reason: SpoolConsumptionReason = Field(
        sa_column=Column(EnumText(SpoolConsumptionReason), nullable=False)
    )
    observed_at: NaiveDatetime | None = None
    finished_at: NaiveDatetime | None = None
    # Digest of the verified physical run, never the controller UUID itself.
    physical_key: str | None = Field(default=None, max_length=64)
    spool_selection_target: str | None = Field(default=None, max_length=70)
    settings_epoch: str = Field(max_length=32)
    settings_version: int = Field(sa_column=Column(BigInteger, nullable=False))
    dispatch_started_at: NaiveDatetime | None = None
    flight_until: NaiveDatetime | None = None
    resolution: SpoolConsumptionResolution | None = Field(
        default=None,
        sa_column=Column(EnumText(SpoolConsumptionResolution), nullable=True),
    )
    resolved_at: NaiveDatetime | None = None
    resolved_by: int | None = Field(
        default=None, foreign_key="users.id", ondelete="SET NULL"
    )
    edit_version: int = Field(default=1, sa_column=Column(BigInteger, nullable=False))
    created_at: NaiveDatetime = Field(default_factory=utcnow)
