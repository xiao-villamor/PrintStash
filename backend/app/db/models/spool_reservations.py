"""App-owned evidence for Spoolman allocation and execution."""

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

from app.db.enum_columns import EnumText, enum_check

from .base import SQLModel


class StockReason(StrEnum):
    SHORTAGE = "stock_shortage"
    UNAVAILABLE = "stock_unavailable"
    OBSERVATION_STALE = "stock_observation_stale"
    SELECTION_CHANGED = "stock_selection_changed"
    DEMAND_UNKNOWN = "stock_demand_unknown"
    ACCOUNTING_PENDING = "stock_accounting_pending"
    REVIEW_REQUIRED = "stock_review_required"


class StockAttemptState(StrEnum):
    CLAIMED = "claimed"
    COMMAND_PENDING = "command_pending"
    TERMINAL = "terminal"
    SETTLED = "settled"


class SpoolReservationSettings(SQLModel, table=True):
    __tablename__ = "spool_reservation_settings"  # type: ignore[assignment]
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: int = Field(default=1, primary_key=True)
    margin_g: str = Field(default="0", max_length=48)
    margin_version: int = Field(default=1, sa_column=Column(BigInteger, nullable=False))
    clock: int = Field(default=0, sa_column=Column(BigInteger, nullable=False))
    last_observation: int = Field(
        default=0, sa_column=Column(BigInteger, nullable=False)
    )

    observation_digest: str | None = Field(default=None, max_length=64)


class SpoolReservationFence(SQLModel, table=True):
    __tablename__ = "spool_reservation_fences"  # type: ignore[assignment]
    __table_args__ = (CheckConstraint("spool_id > 0", name="spool_positive"),)

    selection_target: str = Field(primary_key=True, max_length=70)
    spool_id: int = Field(primary_key=True)
    invalidated: int = Field(sa_column=Column(BigInteger, nullable=False))


class SpoolReservationPlan(SQLModel, table=True):
    __tablename__ = "spool_reservation_plans"  # type: ignore[assignment]
    __table_args__ = (enum_check("hold_reason", StockReason),)

    job_id: int = Field(
        primary_key=True, foreign_key="print_jobs.id", ondelete="CASCADE"
    )
    # Keys are spool IDs. Values are server-verified filament identity facts.
    identities: dict[str, list[int | str | None]] = Field(
        sa_column=Column(JSON, nullable=False)
    )
    # Only the exact physical mismatch seen by the operator can be reused.
    # Legacy allow_mismatch flags cannot supply that evidence on upgrade.
    compatibility_confirmation: str | None = Field(default=None, max_length=64)
    hold_reason: StockReason | None = Field(
        default=None, sa_column=Column(EnumText(StockReason), nullable=True)
    )


_OPEN_ATTEMPT = "state IN ('claimed', 'command_pending')"


class SpoolReservationAttempt(SQLModel, table=True):
    __tablename__ = "spool_reservation_attempts"  # type: ignore[assignment]
    __table_args__ = (
        enum_check("state", StockAttemptState),
        UniqueConstraint("job_id", "dispatch_number"),
        Index(
            "uq_spool_reservations_open_job",
            "job_id",
            unique=True,
            sqlite_where=text(_OPEN_ATTEMPT),
            postgresql_where=text(_OPEN_ATTEMPT),
        ),
        Index("ix_spool_reservations_target_state", "selection_target", "state"),
    )

    id: int | None = Field(default=None, primary_key=True)
    job_id: int | None = Field(
        default=None, foreign_key="print_jobs.id", ondelete="SET NULL", index=True
    )
    # Filled when a command can have run, so an unlinked terminal row can
    # only attach to the same dispatch generation on this live job.
    dispatch_number: int | None = None
    production_attempt_id: int | None = Field(
        default=None,
        foreign_key="production_attempts.id",
        ondelete="SET NULL",
        unique=True,
    )
    printer_id: int | None
    plate_index: int | None
    selection_target: str = Field(max_length=70)
    # Decimal strings round-trip identically on SQLite and PostgreSQL. An
    # unresolved legacy attempt can identify a roll with no known grams.
    demands_g: dict[str, str | None] = Field(sa_column=Column(JSON, nullable=False))
    state: StockAttemptState = Field(
        sa_column=Column(EnumText(StockAttemptState), nullable=False)
    )
    receipt_id: int | None = Field(
        default=None,
        foreign_key="spool_consumption_receipts.id",
        ondelete="SET NULL",
        index=True,
    )
    version: int = Field(default=1, sa_column=Column(BigInteger, nullable=False))
    reviewed_by: int | None = Field(
        default=None, foreign_key="users.id", ondelete="SET NULL"
    )
    reviewed_at: NaiveDatetime | None = None
    resolutions: dict[str, str] | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True), nullable=True)
    )
