"""What each printer needs, what is planned for it and what was done."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.db.models import MaintenanceCare
from app.schemas.fleet import (
    MaintenanceCategory,
    MaintenanceLogRead,
    MaintenanceNote,
    MaintenanceWindowRead,
)
from app.schemas.instants import InputInstant, UtcInstant

IntervalHours = Annotated[int, Field(ge=1, le=100_000)]


class CareIntervalRead(BaseModel):
    care: MaintenanceCare
    print_hours: int


class CareIntervalsUpdate(BaseModel):
    """The kinds of care named here change; the others keep their interval."""

    model_config = ConfigDict(extra="forbid")

    print_hours: dict[MaintenanceCare, IntervalHours] = Field(min_length=1)


class PrinterCareRead(BaseModel):
    care: MaintenanceCare
    last_done_at: UtcInstant
    print_hours_since: float


class PrinterCaresRead(BaseModel):
    printer_id: int
    print_hours: float
    cares: list[PrinterCareRead] = Field(
        description="A kind of care nobody has recorded on the printer is left out."
    )


class FleetCareRead(BaseModel):
    intervals: list[CareIntervalRead]
    printers: list[PrinterCaresRead]
    planned: list[MaintenanceWindowRead]


class ServicePage(BaseModel):
    items: list[MaintenanceLogRead]
    total: int


class ServiceCreate(BaseModel):
    """One visit to a printer, which may cover several kinds of care."""

    model_config = ConfigDict(extra="forbid")

    done: list[MaintenanceCategory] = Field(min_length=1, max_length=8)
    performed_at: InputInstant | None = None
    note: MaintenanceNote | None = None

    @field_validator("done")
    @classmethod
    def each_once(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(name.strip() for name in value))
