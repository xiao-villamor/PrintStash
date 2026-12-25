"""Versioned expense templates and independent period expense receipts."""

from enum import StrEnum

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

from app.db.enum_columns import EnumText, enum_check
from app.db.models.base import SQLModel


class ExpenseCategory(StrEnum):
    CONSUMABLE = "consumable"
    HARDWARE = "hardware"
    LABOR = "labor"
    LICENSING = "licensing"
    PACKAGING = "packaging"
    SHIPPING = "shipping"
    OVERHEAD = "overhead"
    COMMISSION = "commission"
    CUSTOM = "custom"


class ExpenseScope(StrEnum):
    ATTEMPT = "attempt"
    PIECE = "piece"
    LOT = "lot"
    SHIPMENT = "shipment"
    PERIOD = "period"


class ExpenseMode(StrEnum):
    FIXED = "fixed"
    UNIT = "unit"
    DURATION = "duration"
    PERCENTAGE = "percentage"


class ExpenseCatalogCommandKind(StrEnum):
    CREATE_ITEM = "create_item"
    UPDATE_ITEM = "update_item"
    CREATE_PERIOD = "create_period"


class ExpenseItem(SQLModel, table=True):
    __tablename__ = "expense_items"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        CheckConstraint("version > 0", name="positive_version"),
        CheckConstraint(
            "(archived_at IS NULL AND archived_by IS NULL) OR "
            "(archived_at IS NOT NULL AND archived_by IS NOT NULL)",
            name="archive_evidence",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    version: int = 1
    archived_at: NaiveDatetime | None = None
    archived_by: int | None = None


class ExpenseVersion(SQLModel, table=True):
    __tablename__ = "expense_versions"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        UniqueConstraint("item_id", "version", name="uq_expense_versions_revision"),
        UniqueConstraint(
            "item_id", "effective_from", name="uq_expense_versions_effective"
        ),
        enum_check("category", ExpenseCategory),
        enum_check("mode", ExpenseMode),
        CheckConstraint("version > 0", name="positive_version"),
        CheckConstraint("currency_exponent BETWEEN 0 AND 6", name="currency_exponent"),
        CheckConstraint("rate_micros >= 0", name="nonnegative_rate"),
        CheckConstraint(
            "allows_attempt OR allows_piece OR allows_lot OR allows_shipment OR allows_period",
            name="allowed_scope_required",
        ),
        CheckConstraint(
            "(mode = 'percentage' AND base_micros IS NOT NULL "
            "AND base_micros >= 0 AND rate_micros <= 1000000) OR "
            "(mode <> 'percentage' AND base_micros IS NULL)",
            name="percentage_base",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    item_id: int = Field(foreign_key="expense_items.id")
    version: int
    name: str = Field(max_length=200)
    category: ExpenseCategory = Field(
        sa_column=Column(EnumText(ExpenseCategory), nullable=False)
    )
    mode: ExpenseMode = Field(sa_column=Column(EnumText(ExpenseMode), nullable=False))
    allows_attempt: bool
    allows_piece: bool
    allows_lot: bool
    allows_shipment: bool
    allows_period: bool
    # Nonmonetary variant inputs, such as minutes or quantity and unit.
    inputs: dict[str, object] = Field(sa_column=Column(JSON, nullable=False))
    rate_micros: int = Field(sa_column=Column(BigInteger, nullable=False))
    base_micros: int | None = Field(default=None, sa_column=Column(BigInteger))
    currency: str = Field(max_length=3)
    currency_exponent: int
    effective_from: NaiveDatetime
    created_at: NaiveDatetime
    actor_id: int

    @property
    def scopes(self) -> tuple[ExpenseScope, ...]:
        return tuple(
            scope for scope in ExpenseScope if getattr(self, f"allows_{scope.value}")
        )


class ExpensePeriod(SQLModel, table=True):
    __tablename__ = "expense_periods"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        Index("ix_expense_periods_currency_id", "currency", "id"),
        CheckConstraint(
            "starts_at <= effective_at AND effective_at < ends_at", name="interval"
        ),
        CheckConstraint("currency_exponent BETWEEN 0 AND 6", name="currency_exponent"),
        CheckConstraint("total_micros >= 0", name="nonnegative_total"),
    )

    id: int | None = Field(default=None, primary_key=True)
    reference: str = Field(max_length=200)
    currency: str = Field(max_length=3)
    currency_exponent: int
    starts_at: NaiveDatetime
    ends_at: NaiveDatetime
    effective_at: NaiveDatetime
    created_at: NaiveDatetime
    actor_id: int
    calculation_version: int
    total_micros: int = Field(sa_column=Column(BigInteger, nullable=False))


class ExpensePeriodLine(SQLModel, table=True):
    __tablename__ = "expense_period_lines"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        CheckConstraint("position > 0", name="positive_position"),
        CheckConstraint("amount_micros >= 0", name="nonnegative_amount"),
    )

    period_id: int = Field(foreign_key="expense_periods.id", primary_key=True)
    position: int = Field(primary_key=True)
    evidence: dict[str, object] = Field(sa_column=Column(JSON, nullable=False))
    amount_micros: int = Field(sa_column=Column(BigInteger, nullable=False))


class ExpenseCatalogCommand(SQLModel, table=True):
    __tablename__ = "expense_catalog_commands"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        UniqueConstraint("actor_id", "operation", "owner_id", "key"),
        enum_check("operation", ExpenseCatalogCommandKind),
        CheckConstraint(
            "(operation = 'update_item' AND owner_id > 0) OR "
            "(operation <> 'update_item' AND owner_id = 0)",
            name="command_owner",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    actor_id: int
    operation: ExpenseCatalogCommandKind = Field(
        sa_column=Column(EnumText(ExpenseCatalogCommandKind), nullable=False)
    )
    # Create commands address the collection; there is no item ID yet.
    owner_id: int
    key: str = Field(max_length=128)
    request_hash: str = Field(max_length=64)
    receipt: dict[str, object] = Field(sa_column=Column(JSON, nullable=False))
    created_at: NaiveDatetime
