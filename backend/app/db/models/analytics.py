"""Transactional revisions for subjects projected into analytics."""

from enum import StrEnum

from pydantic import NaiveDatetime
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Index,
    Text,
    UniqueConstraint,
    text,
)
from sqlmodel import Field

from app.core.time import utcnow
from app.db.enum_columns import EnumText, enum_check

from .base import SQLModel


class AnalyticsFactKind(StrEnum):
    COST_LEDGER = "cost_ledger"
    COST_ATTEMPT = "cost_attempt"
    COST_LOT = "cost_lot"
    COST_SHIPMENT = "cost_shipment"
    COST_PERIOD = "cost_period"
    COST_METER = "cost_meter"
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
    SEGMENT_FAILURE = "segment_failure"
    TEMPERATURE_FAILURE = "temperature_failure"
    THERMAL_INSTABILITY = "thermal_instability"
    FILAMENT_DRIFT = "filament_drift"
    MAINTENANCE_DRIFT = "maintenance_drift"
    PRINTER_DEGRADATION = "printer_degradation"
    PRINTER_FAILURE = "printer_failure"
    MODEL_FAILURE = "model_failure"
    FILAMENT_WASTE = "filament_waste"
    COST_DRIFT = "cost_drift"
    FLEET_IMBALANCE = "fleet_imbalance"
    SPOOL_SHORTAGE = "spool_shortage"
    QUEUE_RISK = "queue_risk"


class InsightDirection(StrEnum):
    SLOWER = "slower"
    FASTER = "faster"


class InsightFinding(SQLModel, table=True):
    """The latest evidence and lifecycle for a comparable analytics subject."""

    __tablename__ = "insight_findings"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        enum_check("kind", InsightKind),
        enum_check("direction", InsightDirection),
        UniqueConstraint("kind", "printer_id", "filament_profile_id", "slicer_name"),
        UniqueConstraint("kind", "subject", name="uq_insight_findings_subject"),
        CheckConstraint(
            "(kind = 'duration_drift' AND printer_id IS NOT NULL AND filament_profile_id IS NOT NULL "
            "AND slicer_name IS NOT NULL AND direction IS NOT NULL AND duration_factor IS NOT NULL AND subject IS NULL) "
            "OR (kind <> 'duration_drift' AND subject IS NOT NULL AND label IS NOT NULL "
            "AND filament_profile_id IS NULL AND slicer_name IS NULL AND direction IS NULL AND duration_factor IS NULL)",
            name="typed_subject",
        ),
        CheckConstraint("n > 0 AND flagged BETWEEN 0 AND n", name="target_counts"),
        CheckConstraint(
            "reference_n > 0 AND reference_flagged BETWEEN 0 AND reference_n",
            name="reference_counts",
        ),
        CheckConstraint(
            "duration_factor >= 0 AND q_value BETWEEN 0 AND 1", name="evidence_range"
        ),
        CheckConstraint(
            "(kind IN ('fleet_imbalance', 'spool_shortage') AND operational_payload IS NOT NULL AND "
            "n IS NULL AND flagged IS NULL AND reference_n IS NULL AND reference_flagged IS NULL AND q_value IS NULL) OR "
            "(kind NOT IN ('fleet_imbalance', 'spool_shortage') AND operational_payload IS NULL AND "
            "n IS NOT NULL AND flagged IS NOT NULL AND reference_n IS NOT NULL AND reference_flagged IS NOT NULL AND q_value IS NOT NULL)",
            name="typed_evidence",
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
    printer_id: int | None = Field(
        default=None, foreign_key="printers.id", ondelete="CASCADE"
    )
    filament_profile_id: int | None = Field(
        default=None, foreign_key="filament_profiles.id", ondelete="CASCADE"
    )
    model_id: int | None = Field(
        default=None, foreign_key="models.id", ondelete="CASCADE"
    )
    subject: str | None = None
    label: str | None = None
    slicer_name: str | None = None
    direction: InsightDirection | None = Field(
        default=None, sa_column=Column(EnumText(InsightDirection))
    )
    n: int | None = None
    flagged: int | None = None
    reference_n: int | None = None
    reference_flagged: int | None = None
    duration_factor: float | None = None
    q_value: float | None = None
    operational_payload: str | None = None
    daily_evidence: str | None = None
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
    source_epoch: str | None = Field(default=None, max_length=32)
    source_generation: int | None = Field(default=None, sa_column=Column(BigInteger))


class InsightFeedback(SQLModel, table=True):
    """One user's response to a finding episode."""

    __tablename__ = "insight_feedback"  # pyright: ignore[reportAssignmentType]

    finding_id: int = Field(
        primary_key=True, foreign_key="insight_findings.id", ondelete="CASCADE"
    )
    user_id: int = Field(primary_key=True, foreign_key="users.id", ondelete="CASCADE")
    opened_at: NaiveDatetime = Field(primary_key=True)
    dismissed_at: NaiveDatetime | None = None
    snoozed_until: NaiveDatetime | None = None
    helpful: bool | None = Field(default=None, sa_column=Column(Boolean))


class DurationCorrection(SQLModel, table=True):
    """The last explicitly confirmed estimate correction for one printer cohort."""

    __tablename__ = "duration_corrections"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (CheckConstraint("factor > 0", name="positive_factor"),)

    finding_id: int = Field(
        primary_key=True, foreign_key="insight_findings.id", ondelete="CASCADE"
    )
    observed_through: NaiveDatetime
    factor: float


class InsightMaintenance(SQLModel, table=True):
    """One confirmed maintenance window per finding episode."""

    __tablename__ = "insight_maintenance"  # pyright: ignore[reportAssignmentType]

    finding_id: int = Field(
        primary_key=True, foreign_key="insight_findings.id", ondelete="CASCADE"
    )
    opened_at: NaiveDatetime = Field(primary_key=True)
    window_id: int = Field(
        foreign_key="printer_maintenance_windows.id", ondelete="CASCADE"
    )


class InsightSubscription(SQLModel, table=True):
    """An administrator's opt-in to a kind on a configured notification channel."""

    __tablename__ = "insight_subscriptions"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (enum_check("kind", InsightKind),)

    user_id: int = Field(primary_key=True, foreign_key="users.id", ondelete="CASCADE")
    kind: InsightKind = Field(sa_column=Column(EnumText(InsightKind), primary_key=True))
    channel_id: int = Field(
        primary_key=True, foreign_key="notification_channels.id", ondelete="CASCADE"
    )


class StatisticsDashboard(SQLModel, table=True):
    """A user's own arrangement of Statistics panels, private to them."""

    __tablename__ = "statistics_dashboards"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_statistics_dashboards_user_name"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True, ondelete="CASCADE")
    name: str = Field(max_length=80)
    panels_json: str = Field(default="[]", sa_column=Column(Text, nullable=False))
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class StatisticsOverview(SQLModel, table=True):
    """A user's own arrangement of the Statistics overview; absent means the default."""

    __tablename__ = "statistics_overviews"  # pyright: ignore[reportAssignmentType]

    user_id: int = Field(primary_key=True, foreign_key="users.id", ondelete="CASCADE")
    panels_json: str = Field(sa_column=Column(Text, nullable=False))
    updated_at: NaiveDatetime = Field(default_factory=utcnow)
