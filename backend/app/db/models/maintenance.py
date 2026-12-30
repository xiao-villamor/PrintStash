"""How often each kind of care falls due on a printer."""

from enum import StrEnum

from sqlalchemy import CheckConstraint, Column
from sqlmodel import Field

from app.db.enum_columns import EnumText, enum_check

from .base import SQLModel


class MaintenanceCare(StrEnum):
    """The kinds of care PrintStash counts print hours for.

    A maintenance record belongs to one of them when its category is this value.
    """

    LUBRICATION = "lubrication"
    BELTS = "belts"
    NOZZLE = "nozzle"


class MaintenanceInterval(SQLModel, table=True):
    """The print hours someone chose between two rounds of one kind of care."""

    __tablename__ = "maintenance_intervals"  # type: ignore[assignment]
    __table_args__ = (
        enum_check("care", MaintenanceCare),
        CheckConstraint("print_hours > 0", name="print_hours_positive"),
    )

    care: MaintenanceCare = Field(
        sa_column=Column(EnumText(MaintenanceCare), primary_key=True)
    )
    print_hours: int
