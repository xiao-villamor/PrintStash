"""Append-only electricity schedule revisions owned by a printer."""

from enum import StrEnum

from pydantic import NaiveDatetime
from sqlalchemy import JSON, CheckConstraint, Column, Index, UniqueConstraint
from sqlmodel import Field

from app.db.enum_columns import EnumText, enum_check
from app.db.models.base import SQLModel


class TariffKind(StrEnum):
    CALENDAR = "calendar"
    DISABLED = "disabled"


class EnergyTariff(SQLModel, table=True):
    __tablename__ = "energy_tariffs"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        UniqueConstraint("printer_id", "version"),
        Index("ix_energy_tariffs_effective", "printer_id", "effective_at", "version"),
        CheckConstraint("version > 0", name="positive_version"),
        CheckConstraint("effective_at >= recorded_at", name="future_effective"),
        CheckConstraint(
            "(kind = 'calendar') = (calendar IS NOT NULL)", name="calendar_payload"
        ),
        enum_check("kind", TariffKind),
    )

    id: int | None = Field(default=None, primary_key=True)
    printer_id: int | None = Field(foreign_key="printers.id", ondelete="SET NULL")
    version: int
    effective_at: NaiveDatetime
    recorded_at: NaiveDatetime
    created_by: int | None = Field(foreign_key="users.id", ondelete="SET NULL")
    kind: TariffKind = Field(sa_column=Column(EnumText(TariffKind), nullable=False))
    calendar: dict | None = Field(sa_column=Column(JSON(none_as_null=True)))
