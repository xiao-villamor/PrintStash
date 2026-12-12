"""Read-only metering. Each binding freezes one channel configuration for its interval."""

from enum import StrEnum
from typing import ClassVar
from uuid import UUID, uuid4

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
from app.db.encrypted import EncryptedText
from app.db.enum_columns import EnumText, enum_check
from app.db.models.base import SQLModel


class EnergyProvider(StrEnum):
    HOME_ASSISTANT = "home_assistant"
    SHELLY = "shelly"
    TASMOTA = "tasmota"


class EnergyHealth(StrEnum):
    DRAFT = "draft"
    CHECKING = "checking"
    CONNECTED = "connected"
    DELAYED = "delayed"
    NO_DATA = "no_data"
    UNAUTHORIZED = "unauthorized"
    REVIEW = "review"
    PAUSED = "paused"
    RETIRED = "retired"


class Quantity(StrEnum):
    POWER = "power"
    ENERGY = "energy"


class EnergyConnection(SQLModel, table=True):
    __tablename__ = "energy_connections"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        enum_check("provider", EnergyProvider),
        enum_check("health", EnergyHealth),
        CheckConstraint("version > 0", name="positive_version"),
    )

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=100)
    provider: EnergyProvider = Field(
        sa_column=Column(EnumText(EnergyProvider), nullable=False)
    )
    version: int = 1
    health: EnergyHealth = Field(
        default=EnergyHealth.DRAFT,
        sa_column=Column(EnumText(EnergyHealth), nullable=False),
    )
    allow_http: bool = False
    last_success: NaiveDatetime | None = None
    error_code: str | None = Field(default=None, max_length=64)
    created_by: int | None = Field(
        default=None, foreign_key="users.id", ondelete="SET NULL"
    )
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class EnergyCredential(SQLModel, table=True):
    """Health and history remain queryable after key loss or retirement."""

    # Configuration changes are audited on EnergyConnection and EnergyBinding.
    __audit_exclude__: ClassVar[bool] = True
    __tablename__ = "energy_credentials"  # pyright: ignore[reportAssignmentType]

    connection_id: int = Field(
        primary_key=True, foreign_key="energy_connections.id", ondelete="CASCADE"
    )
    endpoint: str = Field(repr=False, sa_column=Column(EncryptedText(), nullable=False))
    username: str | None = Field(
        default=None, repr=False, sa_column=Column(EncryptedText())
    )
    token: str | None = Field(
        default=None, repr=False, sa_column=Column(EncryptedText())
    )


def _active_index(name: str, *columns: str) -> Index:
    active = text("ended_at IS NULL AND printer_id IS NOT NULL")
    return Index(
        f"uq_energy_bindings_{name}",
        *columns,
        unique=True,
        sqlite_where=active,
        postgresql_where=active,
    )


class EnergyBinding(SQLModel, table=True):
    """A replacement closes the old row, even when only the entity changes.

    A binding is also the counter namespace. Deltas must never cross bindings.
    Printer deletion severs access without deleting historical evidence.
    """

    __tablename__ = "energy_bindings"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        enum_check("health", EnergyHealth),
        CheckConstraint("ended_at IS NULL OR ended_at >= started_at", name="interval"),
        CheckConstraint(
            "cadence_s IN (5, 15, 30, 60) AND publication_s > 0", name="cadence"
        ),
        CheckConstraint("max_power_w > 0", name="max_power"),
        CheckConstraint(
            "power_entity IS NOT NULL OR energy_entity IS NOT NULL", name="sensor"
        ),
        _active_index("printer", "printer_id"),
        _active_index("outlet", "physical_id"),
        _active_index("power", "connection_id", "power_entity"),
        _active_index("energy", "connection_id", "energy_entity"),
        Index("ix_energy_bindings_intervals", "printer_id", "started_at", "id"),
        Index("ix_energy_bindings_connection", "connection_id", "ended_at"),
    )

    id: int | None = Field(default=None, primary_key=True)
    connection_id: int = Field(foreign_key="energy_connections.id")
    connection_version: int
    printer_id: int | None = Field(foreign_key="printers.id", ondelete="SET NULL")
    physical_id: str = Field(max_length=160)
    power_entity: str | None = Field(default=None, max_length=255)
    energy_entity: str | None = Field(default=None, max_length=255)
    derived: bool = False
    confirmed_total: bool = False
    cadence_s: int = 30
    publication_s: int = 30
    max_power_w: int = 3600
    fingerprint: str | None = Field(default=None, max_length=128)
    health: EnergyHealth = Field(
        default=EnergyHealth.CONNECTED,
        sa_column=Column(EnumText(EnergyHealth), nullable=False),
    )
    last_success: NaiveDatetime | None = None
    error_code: str | None = Field(default=None, max_length=64)
    started_at: NaiveDatetime = Field(default_factory=utcnow)
    ended_at: NaiveDatetime | None = None
    created_by: int | None = Field(
        default=None, foreign_key="users.id", ondelete="SET NULL"
    )


class EnergyWork(SQLModel, table=True):
    """One durable deadline per binding. Unbound rows are short-lived admin probes."""

    # Configuration changes are audited on EnergyConnection and EnergyBinding.
    __audit_exclude__: ClassVar[bool] = True
    __tablename__ = "energy_work"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        enum_check("health", EnergyHealth),
        CheckConstraint(
            "(binding_id IS NULL) = (expires_at IS NOT NULL)", name="probe_expiry"
        ),
        UniqueConstraint("binding_id"),
        Index("ix_energy_work_due", "due_at", "id"),
        Index("ix_energy_work_connection", "connection_id", "created_at"),
        Index("ix_energy_work_expiry", "expires_at"),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    connection_id: int = Field(foreign_key="energy_connections.id")
    connection_version: int
    binding_id: int | None = Field(default=None, foreign_key="energy_bindings.id")
    actor_id: int | None = Field(
        default=None, foreign_key="users.id", ondelete="SET NULL"
    )
    health: EnergyHealth = Field(
        default=EnergyHealth.CHECKING,
        sa_column=Column(EnumText(EnergyHealth), nullable=False),
    )
    selection: dict = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    result: dict | None = Field(default=None, sa_column=Column(JSON))
    error_code: str | None = Field(default=None, max_length=64)
    failures: int = 0
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    due_at: NaiveDatetime | None = Field(default_factory=utcnow)
    expires_at: NaiveDatetime | None = None
    lease_id: UUID | None = None


class EnergyReading(SQLModel, table=True):
    """Physical reports in mW or mWh. Poll time is never a substitute for source time."""

    # Configuration changes are audited on EnergyConnection and EnergyBinding.
    __audit_exclude__: ClassVar[bool] = True
    __tablename__ = "energy_readings"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        enum_check("quantity", Quantity),
        CheckConstraint("value >= 0 AND epoch >= 0 AND resolution > 0", name="bounds"),
        UniqueConstraint("binding_id", "quantity", "epoch", "source_key"),
        Index("ix_energy_readings_series", "binding_id", "observed_at", "id"),
        Index("ix_energy_readings_retention", "received_at", "id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    binding_id: int = Field(foreign_key="energy_bindings.id")
    quantity: Quantity = Field(sa_column=Column(EnumText(Quantity), nullable=False))
    observed_at: NaiveDatetime
    requested_at: NaiveDatetime | None = None
    received_at: NaiveDatetime = Field(default_factory=utcnow)
    source_key: str = Field(max_length=160)
    epoch: int = 0
    value: int = Field(sa_column=Column(BigInteger, nullable=False))
    unit: str = Field(max_length=8)
    resolution: int = Field(default=1, sa_column=Column(BigInteger, nullable=False))
    verified_time: bool = True
