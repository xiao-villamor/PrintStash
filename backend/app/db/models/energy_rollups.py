"""Additive metering projections and their raw-series positions."""

from enum import StrEnum
from typing import ClassVar

from pydantic import NaiveDatetime
from sqlalchemy import BigInteger, CheckConstraint, Column, Index
from sqlmodel import Field

from app.db.enum_columns import EnumText, enum_check
from app.db.models.base import SQLModel
from app.db.models.energy import Quantity


class RollupGrain(StrEnum):
    HOUR = "hour"
    DAY = "day"


class EnergyRollup(SQLModel, table=True):
    """UTC buckets. Coverage distinguishes measured zero from missing data."""

    __audit_exclude__: ClassVar[bool] = True
    __tablename__ = "energy_rollups"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        enum_check("grain", RollupGrain),
        Index("ix_energy_rollups_retention", "grain", "bucket_start", "binding_id"),
        CheckConstraint(
            "valid_mwh = printing_mwh + idle_mwh + other_mwh + unassigned_mwh",
            name="counter_balance",
        ),
        CheckConstraint(
            "printing_mwh >= 0 AND idle_mwh >= 0 AND other_mwh >= 0 "
            "AND unassigned_mwh >= 0 AND counter_covered_us >= 0 "
            "AND estimated_counter_covered_us BETWEEN 0 AND counter_covered_us "
            "AND power_covered_us >= 0 AND power_integral_twice_mw_us >= 0",
            name="nonnegative_totals",
        ),
    )

    binding_id: int = Field(primary_key=True, foreign_key="energy_bindings.id")
    grain: RollupGrain = Field(
        sa_column=Column(EnumText(RollupGrain), primary_key=True, nullable=False)
    )
    bucket_start: NaiveDatetime = Field(primary_key=True)
    valid_mwh: int = Field(default=0, sa_type=BigInteger)
    printing_mwh: int = Field(default=0, sa_type=BigInteger)
    idle_mwh: int = Field(default=0, sa_type=BigInteger)
    other_mwh: int = Field(default=0, sa_type=BigInteger)
    unassigned_mwh: int = Field(default=0, sa_type=BigInteger)
    counter_covered_us: int = Field(default=0, sa_type=BigInteger)
    estimated_counter_covered_us: int = Field(default=0, sa_type=BigInteger)
    power_integral_twice_mw_us: int = Field(default=0, sa_type=BigInteger)
    power_covered_us: int = Field(default=0, sa_type=BigInteger)


class EnergyRetentionPosition(SQLModel, table=True):
    """The first timestamp group eligible to produce another outgoing pair."""

    __audit_exclude__: ClassVar[bool] = True
    __tablename__ = "energy_retention_positions"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        enum_check("quantity", Quantity),
        CheckConstraint(
            "(anchor_at IS NULL) = (anchor_max_id IS NULL) "
            "AND (anchor_at IS NOT NULL OR NOT retain_anchor) AND passes >= 0",
            name="valid_position",
        ),
    )

    binding_id: int = Field(primary_key=True, foreign_key="energy_bindings.id")
    quantity: Quantity = Field(
        sa_column=Column(EnumText(Quantity), primary_key=True, nullable=False)
    )
    anchor_at: NaiveDatetime | None = None
    # Deliberately a value, independent of the lifetime of the reading row.
    anchor_max_id: int | None = None
    retain_anchor: bool = False
    passes: int = Field(default=0, sa_type=BigInteger)
