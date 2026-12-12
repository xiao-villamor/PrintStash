"""Financial lots, exclusive physical-attempt assignments and command receipts."""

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
from sqlmodel import Field, SQLModel

from app.core.time import utcnow
from app.db.enum_columns import EnumText, enum_check


class LotState(StrEnum):
    DRAFT = "draft"
    CLOSED = "closed"
    ARCHIVED = "archived"


class LotAction(StrEnum):
    CREATE = "create"
    PATCH = "patch"
    CONFIRM_OUTPUT = "confirm-output"
    CLOSE = "close"
    ARCHIVE = "archive"


_LIVE_BUILD = text("build_id IS NOT NULL AND state <> 'archived'")
_ACTIVE_ATTEMPT = text("active")
_CREATE_SCOPE = text("owner_id IS NULL")


class CostLot(SQLModel, table=True):
    __tablename__ = "cost_lots"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        enum_check("state", LotState),
        CheckConstraint("version > 0", name="version_positive"),
        CheckConstraint(
            "accepted_units >= 0 AND accepted_units < 9223372036854775807",
            name="accepted_units_range",
        ),
        CheckConstraint(
            "(state = 'closed' AND total_micros IS NOT NULL AND total_micros >= 0 "
            "AND closed_at IS NOT NULL AND receipt IS NOT NULL AND confirmation IS NOT NULL)"
            " OR (state <> 'closed' AND total_micros IS NULL AND closed_at IS NULL AND receipt IS NULL)",
            name="closed_lot_has_receipt",
        ),
        Index(
            "uq_cost_lots_live_build",
            "build_id",
            unique=True,
            sqlite_where=_LIVE_BUILD,
            postgresql_where=_LIVE_BUILD,
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    reference: str = Field(max_length=200)
    currency: str = Field(max_length=3)
    accepted_units: int = Field(default=0, sa_type=BigInteger)
    state: LotState = Field(
        default=LotState.DRAFT, sa_column=Column(EnumText(LotState), nullable=False)
    )
    version: int = 1
    total_micros: int | None = Field(default=None, sa_type=BigInteger)
    closed_at: NaiveDatetime | None = None
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    build_id: int | None = Field(
        default=None, foreign_key="multipart_builds.id", index=True
    )
    lot_lines: list[dict] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    piece_lines: list[dict] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    confirmation: dict | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True))
    )
    receipt: dict | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True))
    )


class CostLotAttempt(SQLModel, table=True):
    __tablename__ = "cost_lot_attempts"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        CheckConstraint(
            "(receipt IS NULL AND currency IS NULL AND total_micros IS NULL) "
            "OR (active AND receipt IS NOT NULL AND currency IS NOT NULL "
            "AND total_micros IS NOT NULL AND total_micros >= 0)",
            name="charged_assignment_has_receipt",
        ),
        Index(
            "uq_cost_lot_attempts_active_attempt",
            "attempt_id",
            unique=True,
            sqlite_where=_ACTIVE_ATTEMPT,
            postgresql_where=_ACTIVE_ATTEMPT,
        ),
    )

    lot_id: int = Field(foreign_key="cost_lots.id", primary_key=True)
    attempt_id: int = Field(
        foreign_key="production_attempts.id", primary_key=True, index=True
    )
    # Archived drafts retain their selection for history and release exclusivity.
    # A closed lot retains its claims permanently.
    active: bool = True
    currency: str | None = Field(default=None, max_length=3)
    total_micros: int | None = Field(default=None, sa_type=BigInteger)
    receipt: dict | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True))
    )


class CostLotCommand(SQLModel, table=True):
    __tablename__ = "cost_lot_commands"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        UniqueConstraint(
            "actor_id",
            "operation",
            "owner_id",
            "idempotency_key",
            name="uq_cost_lot_commands_scope_key",
        ),
        Index(
            "uq_cost_lot_commands_create_key",
            "actor_id",
            "operation",
            "idempotency_key",
            unique=True,
            sqlite_where=_CREATE_SCOPE,
            postgresql_where=_CREATE_SCOPE,
        ),
        enum_check("operation", LotAction),
        CheckConstraint(
            "(operation = 'create' AND owner_id IS NULL) OR "
            "(operation <> 'create' AND owner_id IS NOT NULL AND owner_id = lot_id)",
            name="command_owner",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    # Historical actor ID. Deleting a user must not delete financial receipts.
    actor_id: int
    operation: LotAction = Field(sa_column=Column(EnumText(LotAction), nullable=False))
    owner_id: int | None
    lot_id: int = Field(foreign_key="cost_lots.id", index=True)
    idempotency_key: str = Field(max_length=128)
    request_digest: str = Field(max_length=64)
    receipt: dict = Field(sa_column=Column(JSON, nullable=False))
    created_at: NaiveDatetime = Field(default_factory=utcnow)
