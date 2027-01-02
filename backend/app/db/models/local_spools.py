"""Filament rolls PrintStash keeps itself, and every change to their balance."""

from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import NaiveDatetime
from sqlalchemy import JSON, BigInteger, CheckConstraint, Column, Index, text
from sqlmodel import Field

from app.core.time import utcnow
from app.db.enum_columns import EnumText, enum_check
from app.db.models.base import SQLModel

_OPENING = text("kind = 'opening'")


class SpoolMovementKind(StrEnum):
    OPENING = "opening"
    GROSS = "gross"
    NET = "net"
    ADJUST = "adjust"


class LocalSpool(SQLModel, table=True):
    """One physical roll. ``remaining_mg`` equals the balance of its last movement."""

    __tablename__ = "local_spools"
    __table_args__ = (
        CheckConstraint("revision > 0", name="revision_positive"),
        CheckConstraint("initial_mg > 0", name="initial_positive"),
        CheckConstraint("remaining_mg >= 0", name="remaining_not_negative"),
        CheckConstraint("tare_mg IS NULL OR tare_mg >= 0", name="tare_not_negative"),
    )

    id: int | None = Field(default=None, primary_key=True)
    revision: int = Field(default=1, sa_column=Column(BigInteger, nullable=False))
    name: str = Field(max_length=200)
    material: str = Field(max_length=64)
    color_hex: str | None = Field(default=None, max_length=6)
    vendor: str | None = Field(default=None, max_length=200)
    pending_nfc_uid: str | None = Field(default=None, max_length=14)
    nfc_uid: str | None = Field(default=None, max_length=14, unique=True, index=True)
    location: str | None = Field(default=None, max_length=200)
    specifications: dict | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True), nullable=True)
    )
    tare_mg: int | None = Field(default=None, sa_type=BigInteger)
    initial_mg: int = Field(sa_type=BigInteger)
    remaining_mg: int = Field(sa_type=BigInteger)
    archived: bool = False
    created_at: NaiveDatetime = Field(default_factory=utcnow)


class LocalSpoolMovement(SQLModel, table=True):
    """An append-only balance change; a correction is another movement."""

    __tablename__ = "local_spool_movements"
    __table_args__ = (
        enum_check("kind", SpoolMovementKind),
        CheckConstraint("balance_mg >= 0", name="balance_not_negative"),
        CheckConstraint(
            "kind <> 'opening' OR delta_mg = balance_mg", name="opening_balance"
        ),
        Index(
            "uq_local_spool_movements_opening",
            "spool_id",
            unique=True,
            sqlite_where=_OPENING,
            postgresql_where=_OPENING,
        ),
        Index("ix_local_spool_movements_history", "spool_id", "id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    spool_id: int = Field(foreign_key="local_spools.id")
    kind: SpoolMovementKind = Field(
        sa_column=Column(EnumText(SpoolMovementKind), nullable=False)
    )
    delta_mg: int = Field(sa_type=BigInteger)
    balance_mg: int = Field(sa_type=BigInteger)
    reason: str = Field(max_length=200)
    operation_id: str = Field(max_length=36, unique=True)
    request_digest: str = Field(max_length=64)
    actor_id: int | None = Field(
        default=None, foreign_key="users.id", ondelete="SET NULL"
    )
    created_at: NaiveDatetime = Field(default_factory=utcnow)


class LocalManufacturer(SQLModel, table=True):
    """Reusable defaults. Each physical spool keeps the values it was opened with."""

    __tablename__ = "local_manufacturers"
    __table_args__ = (
        CheckConstraint("revision > 0", name="revision_positive"),
        CheckConstraint("tare_mg IS NULL OR tare_mg >= 0", name="tare_not_negative"),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    revision: int = Field(default=1, sa_column=Column(BigInteger, nullable=False))
    name: str = Field(max_length=200)
    name_key: str = Field(max_length=600, unique=True)
    tare_mg: int | None = Field(default=None, sa_type=BigInteger)
    notes: str | None = Field(default=None, max_length=4000)
    custom_fields: dict | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True), nullable=True)
    )


class InventoryFieldKind(StrEnum):
    TEXT = "text"
    NUMBER = "number"
    DATE = "date"
    BOOLEAN = "boolean"


class InventoryField(SQLModel, table=True):
    """Reusable suggestions independent of values already recorded on stock."""

    __tablename__ = "inventory_fields"
    __table_args__ = (enum_check("kind", InventoryFieldKind),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    name: str = Field(max_length=200)
    name_key: str = Field(max_length=600, unique=True)
    kind: InventoryFieldKind = Field(
        sa_column=Column(EnumText(InventoryFieldKind), nullable=False)
    )
