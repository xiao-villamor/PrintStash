"""Transactional revisions for subjects projected into analytics."""

from enum import StrEnum

from pydantic import NaiveDatetime
from sqlalchemy import BigInteger, CheckConstraint, Column, Index, text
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
