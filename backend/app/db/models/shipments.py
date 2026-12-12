"""Shipment owners, live ordinal claims and immutable revision receipts."""

from enum import StrEnum

from pydantic import NaiveDatetime
from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Column,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    text,
)
from sqlmodel import Field, SQLModel

from app.core.time import utcnow
from app.db.enum_columns import EnumText, enum_check


class ShipmentState(StrEnum):
    DRAFT = "draft"
    RESERVED = "reserved"
    DISPATCHED = "dispatched"
    CANCELLED = "cancelled"


class ClaimState(StrEnum):
    RESERVED = "reserved"
    SHIPPED = "shipped"
    RETURNED_UNUSABLE = "returned_unusable"


class ShipmentAction(StrEnum):
    CREATE = "create"
    PATCH = "patch"
    RESERVE = "reserve"
    DISPATCH = "dispatch"
    CANCEL = "cancel"
    RETURN = "return"
    REPLACE = "replace"
    CREDIT = "credit"


class Shipment(SQLModel, table=True):
    __tablename__ = "shipments"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        enum_check("state", ShipmentState),
        CheckConstraint("version > 0", name="version_positive"),
        CheckConstraint(
            "(state = 'dispatched') = (dispatched_at IS NOT NULL)",
            name="dispatch_has_date",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    state: ShipmentState = Field(
        sa_column=Column(EnumText(ShipmentState), nullable=False)
    )
    version: int
    reference: str | None = Field(max_length=200)
    currency: str = Field(max_length=3)
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    dispatched_at: NaiveDatetime | None = None


class ShipmentClaim(SQLModel, table=True):
    __tablename__ = "shipment_claims"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        enum_check("state", ClaimState),
        CheckConstraint('start > 0 AND "end" > start', name="positive_range"),
    )

    lot_id: int = Field(primary_key=True, foreign_key="cost_lots.id")
    start: int = Field(primary_key=True, sa_type=BigInteger)
    end: int = Field(sa_type=BigInteger)
    shipment_id: int = Field(foreign_key="shipments.id", index=True)
    state: ClaimState = Field(sa_column=Column(EnumText(ClaimState), nullable=False))


class ShipmentRevision(SQLModel, table=True):
    __tablename__ = "shipment_revisions"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        enum_check("operation", ShipmentAction),
        CheckConstraint("version > 0", name="version_positive"),
    )

    shipment_id: int = Field(primary_key=True, foreign_key="shipments.id")
    version: int = Field(primary_key=True)
    operation: ShipmentAction = Field(
        sa_column=Column(EnumText(ShipmentAction), nullable=False)
    )
    receipt: dict = Field(sa_column=Column(JSON, nullable=False))


_CREATE_SCOPE = text("owner_id IS NULL")


class ShipmentCommand(SQLModel, table=True):
    __tablename__ = "shipment_commands"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        UniqueConstraint(
            "actor_id",
            "operation",
            "owner_id",
            "idempotency_key",
            name="uq_shipment_command_scope_key",
        ),
        Index(
            "uq_shipment_command_create_key",
            "actor_id",
            "operation",
            "idempotency_key",
            unique=True,
            sqlite_where=_CREATE_SCOPE,
            postgresql_where=_CREATE_SCOPE,
        ),
        ForeignKeyConstraint(
            ["shipment_id", "version"],
            ["shipment_revisions.shipment_id", "shipment_revisions.version"],
        ),
        enum_check("operation", ShipmentAction),
        CheckConstraint(
            "(operation = 'create' AND owner_id IS NULL) OR "
            "(operation <> 'create' AND owner_id IS NOT NULL AND owner_id = shipment_id)",
            name="command_owner",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    # Historical identity and create scope survive account deletion.
    actor_id: int
    operation: ShipmentAction = Field(
        sa_column=Column(EnumText(ShipmentAction), nullable=False)
    )
    owner_id: int | None
    shipment_id: int = Field(index=True)
    version: int
    idempotency_key: str = Field(max_length=128)
    request_digest: str = Field(max_length=64)
