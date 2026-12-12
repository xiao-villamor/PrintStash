"""Opt-in printer rules, explicit inactivity evidence and operational episodes."""

from enum import StrEnum
from typing import ClassVar

from pydantic import NaiveDatetime
from sqlalchemy import BigInteger, CheckConstraint, Column, Index, text
from sqlmodel import Field

from app.db.enum_columns import EnumText, enum_check
from app.db.models.base import SQLModel

MIN_WINDOW_MINUTES = 5
MAX_WINDOW_MINUTES = 1440
MAX_IDLE_WATTS = 100_000
MAX_DEVIATION_PERCENT = 10_000


class EnergyAlertKind(StrEnum):
    CREDENTIAL = "credential"
    MISSING_DATA = "missing_data"
    HIGH_IDLE = "high_idle"
    COST_DEVIATION = "cost_deviation"


class EnergyAlertRule(SQLModel, table=True):
    __tablename__ = "energy_alert_rules"  # pyright: ignore[reportAssignmentType]
    __audit_exclude__: ClassVar[bool] = True
    __table_args__ = (
        enum_check("kind", EnergyAlertKind),
        CheckConstraint(
            f"version > 0 AND window_minutes BETWEEN {MIN_WINDOW_MINUTES} "
            f"AND {MAX_WINDOW_MINUTES} AND min_coverage_percent BETWEEN 1 AND 100",
            name="bounds",
        ),
        CheckConstraint(
            "(kind IN ('credential', 'missing_data') AND threshold IS NULL) OR "
            f"(kind = 'high_idle' AND threshold IS NOT NULL AND threshold BETWEEN 1 AND {MAX_IDLE_WATTS}) OR "
            f"(kind = 'cost_deviation' AND threshold IS NOT NULL AND threshold BETWEEN 1 AND {MAX_DEVIATION_PERCENT})",
            name="threshold",
        ),
        CheckConstraint(
            "(condition_since IS NULL) = (condition_key IS NULL)", name="condition_pair"
        ),
        Index("ix_energy_alert_rules_due", "enabled", "next_evaluation_at", "id"),
        Index("uq_energy_alert_rules_printer_kind", "printer_id", "kind", unique=True),
    )

    id: int | None = Field(default=None, primary_key=True)
    printer_id: int = Field(foreign_key="printers.id", ondelete="CASCADE")
    kind: EnergyAlertKind = Field(
        sa_column=Column(EnumText(EnergyAlertKind), nullable=False)
    )
    enabled: bool
    version: int
    window_minutes: int
    min_coverage_percent: int
    threshold: int | None
    created_at: NaiveDatetime
    updated_at: NaiveDatetime
    updated_by: int | None = Field(foreign_key="users.id", ondelete="SET NULL")
    next_evaluation_at: NaiveDatetime
    condition_since: NaiveDatetime | None = None
    condition_key: str | None = Field(default=None, max_length=64)


class EnergyAlertCostReference(SQLModel, table=True):
    """Expected electricity expense per hour, effective from admission."""

    __tablename__ = "energy_alert_cost_references"  # pyright: ignore[reportAssignmentType]
    __audit_exclude__: ClassVar[bool] = True
    __table_args__ = (CheckConstraint("micros_per_hour > 0", name="positive_amount"),)

    rule_id: int = Field(
        primary_key=True, foreign_key="energy_alert_rules.id", ondelete="CASCADE"
    )
    currency: str = Field(primary_key=True, max_length=3)
    micros_per_hour: int = Field(sa_type=BigInteger)
    effective_at: NaiveDatetime


class EnergyIdleInterval(SQLModel, table=True):
    """A trusted producer's explicit, verified claim over a finished UTC interval."""

    __tablename__ = "energy_idle_intervals"  # pyright: ignore[reportAssignmentType]
    __audit_exclude__: ClassVar[bool] = True
    __table_args__ = (
        CheckConstraint("started_at < ended_at", name="nonempty_interval"),
        Index(
            "ix_energy_idle_intervals_recent", "printer_id", "ended_at", "started_at"
        ),
    )

    printer_id: int = Field(
        primary_key=True, foreign_key="printers.id", ondelete="CASCADE"
    )
    started_at: NaiveDatetime = Field(primary_key=True)
    ended_at: NaiveDatetime = Field(primary_key=True)


class EnergyAlertEpisode(SQLModel, table=True):
    """Keep opening and recovery times without retaining metering payloads."""

    __tablename__ = "energy_alert_episodes"  # pyright: ignore[reportAssignmentType]
    __audit_exclude__: ClassVar[bool] = True
    __table_args__ = (
        CheckConstraint(
            "recovered_at IS NULL OR recovered_at >= opened_at", name="time_order"
        ),
        Index(
            "uq_energy_alert_episodes_open",
            "rule_id",
            unique=True,
            sqlite_where=text("recovered_at IS NULL"),
            postgresql_where=text("recovered_at IS NULL"),
        ),
        Index("ix_energy_alert_episodes_history", "rule_id", "opened_at", "id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    rule_id: int = Field(foreign_key="energy_alert_rules.id", ondelete="CASCADE")
    opened_at: NaiveDatetime
    recovered_at: NaiveDatetime | None = None
