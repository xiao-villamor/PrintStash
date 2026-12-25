"""Append-only settlement history indexed by execution, independently of job retries."""

from enum import StrEnum
from typing import ClassVar

from pydantic import NaiveDatetime
from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Column,
    Index,
    UniqueConstraint,
)
from sqlmodel import Field

from app.core.time import utcnow
from app.db.enum_columns import EnumText, enum_check
from app.db.models.base import SQLModel


class ReceiptState(StrEnum):
    PROVISIONAL = "provisional"
    CLOSED = "closed"
    INCOMPLETE = "incomplete"


class AttemptReceipt(SQLModel, table=True):
    __tablename__ = "attempt_receipts"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        enum_check("state", ReceiptState),
        CheckConstraint("version > 0", name="positive_version"),
        CheckConstraint(
            "state != 'closed' OR (total_micros IS NOT NULL AND currency IS NOT NULL)",
            name="closed_total",
        ),
        UniqueConstraint("attempt_id", "version"),
        UniqueConstraint(
            "actor_id", "attempt_id", "command_key", name="uq_attempt_receipts_command"
        ),
        Index("ix_attempt_receipts_created", "created_at", "id"),
    )
    id: int | None = Field(default=None, primary_key=True)
    attempt_id: int = Field(foreign_key="production_attempts.id")
    version: int
    previous_id: int | None = Field(default=None, foreign_key="attempt_receipts.id")
    state: ReceiptState = Field(
        sa_column=Column(EnumText(ReceiptState), nullable=False)
    )
    command_key: str = Field(max_length=128)
    command_hash: str = Field(max_length=64)
    currency: str | None = Field(default=None, max_length=3)
    total_micros: int | None = Field(default=None, sa_column=Column(BigInteger))
    energy_mwh: int | None = Field(default=None, sa_column=Column(BigInteger))
    snapshot: dict = Field(sa_column=Column(JSON, nullable=False))
    actor_id: int | None = Field(
        default=None, foreign_key="users.id", ondelete="SET NULL"
    )
    reason: str | None = Field(default=None, max_length=512)
    created_at: NaiveDatetime = Field(default_factory=utcnow)


class SettlementIssue(StrEnum):
    """Why a print left the ordinary path to its automatic receipt."""

    FAILED = "reconciliation_failed"
    WITHDRAWN = "reconciliation_withdrawn"
    SET_APART = "reconciliation_set_apart"


class AttemptSettlement(SQLModel, table=True):
    """The next reconciliation deadline belongs to the physical run, never the queue row."""

    __audit_exclude__: ClassVar[bool] = True
    __tablename__ = "attempt_settlements"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (Index("ix_attempt_settlements_due", "due_at", "attempt_id"),)

    attempt_id: int = Field(primary_key=True, foreign_key="production_attempts.id")
    due_at: NaiveDatetime | None = None
    error_code: str | None = Field(default=None, max_length=64)
    public_energy: dict | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True))
    )
    proposal: dict | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True))
    )


class AttemptBackfill(SQLModel, table=True):
    """High-water mark for a single upgrade, independent of future queue activity."""

    __tablename__ = "attempt_backfill"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        CheckConstraint("id=1 AND cursor >= 0 AND cursor <= ceiling", name="bounds"),
    )
    id: int = Field(default=1, primary_key=True)
    cursor: int = 0
    ceiling: int
    linked: int = 0
    paused: bool = False
