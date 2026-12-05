"""Transactional revisions for subjects projected into analytics."""

from enum import StrEnum

from pydantic import NaiveDatetime
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    Index,
    UniqueConstraint,
    text,
)
from sqlmodel import Field

from app.db.enum_columns import EnumText, enum_check

from .base import SQLModel


class AnalyticsFactKind(StrEnum):
    PRINT_JOB = "print_job"
    PRINTER = "printer"
    MODEL = "model"
    COLLECTION = "collection"
    REVISION = "revision"
    FILAMENT_PROFILE = "filament_profile"
    SPOOL = "spool"
    USER = "user"
    ARTIFACT = "artifact"
    MAINTENANCE_EVENT = "maintenance_event"
    MAINTENANCE_WINDOW = "maintenance_window"
    PRINT_TELEMETRY_SUMMARY = "print_telemetry_summary"


_PENDING = text("applied_revision < revision")


class AnalyticsChange(SQLModel, table=True):
    __tablename__ = "analytics_changes"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        enum_check("fact_kind", AnalyticsFactKind),
        CheckConstraint(
            "revision > 0 AND applied_revision >= 0 AND applied_revision <= revision",
            name="valid_revisions",
        ),
        Index(
            "ix_analytics_changes_pending",
            "fact_kind",
            "subject_id",
            sqlite_where=_PENDING,
            postgresql_where=_PENDING,
        ),
    )

    fact_kind: AnalyticsFactKind = Field(
        sa_column=Column(EnumText(AnalyticsFactKind), primary_key=True)
    )
    subject_id: int = Field(primary_key=True)
    revision: int = Field(sa_column=Column(BigInteger, nullable=False))
    applied_revision: int = Field(sa_column=Column(BigInteger, nullable=False))


class AnalyticsProjectionState(SQLModel, table=True):
    """The source incarnation and layout installed in the analytics file."""

    __tablename__ = "analytics_projection_state"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: int = Field(default=1, primary_key=True)
    source_epoch: str = Field(max_length=32)
    destination: str = Field(max_length=64)
    layout: int
    layout_fingerprint: str | None = Field(default=None, max_length=64)
    verified_at: NaiveDatetime | None = None
    applied_generation: int = Field(
        default=0, sa_column=Column(BigInteger, nullable=False, server_default="0")
    )


class AnalyticsTelemetryStart(SQLModel, table=True):
    """First durable sampling occurrence for this source vault."""

    __tablename__ = "analytics_telemetry_start"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: int = Field(default=1, primary_key=True)
    sampled_at: NaiveDatetime


class PrintTelemetrySummary(SQLModel, table=True):
    """Durable thermal evidence associated with one recorded print."""

    __tablename__ = "print_telemetry_summaries"  # pyright: ignore[reportAssignmentType]

    print_job_id: int = Field(
        primary_key=True, foreign_key="print_jobs.id", ondelete="CASCADE"
    )
    samples: int
    missed_samples: int
    nozzle_peak_c: float | None
    nozzle_mean_c: float | None
    bed_peak_c: float | None
    bed_mean_c: float | None
    chamber_peak_c: float | None
    chamber_mean_c: float | None
    nozzle_mean_deviation_c: float | None
    bed_mean_deviation_c: float | None
    nozzle_heatup_seconds: int | None
    bed_heatup_seconds: int | None


class InsightKind(StrEnum):
    DURATION_DRIFT = "duration_drift"


class InsightDirection(StrEnum):
    SLOWER = "slower"
    FASTER = "faster"


class InsightFinding(SQLModel, table=True):
    """The latest evidence and lifecycle for one comparable printer cohort."""

    __tablename__ = "insight_findings"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        enum_check("kind", InsightKind),
        enum_check("direction", InsightDirection),
        UniqueConstraint("kind", "printer_id", "filament_profile_id", "slicer_name"),
        CheckConstraint("n > 0 AND flagged BETWEEN 0 AND n", name="target_counts"),
        CheckConstraint(
            "reference_n > 0 AND reference_flagged BETWEEN 0 AND reference_n",
            name="reference_counts",
        ),
        CheckConstraint(
            "duration_factor >= 0 AND q_value BETWEEN 0 AND 1", name="evidence_range"
        ),
        CheckConstraint("opened_at <= observed_through", name="observation_order"),
        CheckConstraint(
            "resolved_at IS NULL OR resolved_at >= observed_through",
            name="resolution_order",
        ),
        Index(
            "ix_insight_findings_active",
            "kind",
            "resolved_at",
            "observed_through",
            "id",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    kind: InsightKind = Field(sa_column=Column(EnumText(InsightKind), nullable=False))
    printer_id: int = Field(foreign_key="printers.id", ondelete="CASCADE")
    filament_profile_id: int = Field(
        foreign_key="filament_profiles.id", ondelete="CASCADE"
    )
    slicer_name: str
    direction: InsightDirection = Field(
        sa_column=Column(EnumText(InsightDirection), nullable=False)
    )
    n: int
    flagged: int
    reference_n: int
    reference_flagged: int
    duration_factor: float
    q_value: float
    opened_at: NaiveDatetime
    observed_through: NaiveDatetime
    resolved_at: NaiveDatetime | None = None


class InsightResolution(SQLModel, table=True):
    """A closed occurrence survives a later recurrence of the same finding."""

    __tablename__ = "insight_resolutions"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (CheckConstraint("opened_at < resolved_at", name="episode_order"),)

    finding_id: int = Field(
        primary_key=True, foreign_key="insight_findings.id", ondelete="CASCADE"
    )
    opened_at: NaiveDatetime = Field(primary_key=True)
    resolved_at: NaiveDatetime


class InsightEvaluation(SQLModel, table=True):
    """The last reconciled occurrence, including evaluations with no findings."""

    __tablename__ = "insight_evaluations"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (enum_check("kind", InsightKind),)

    kind: InsightKind = Field(sa_column=Column(EnumText(InsightKind), primary_key=True))
    evaluated_through: NaiveDatetime
