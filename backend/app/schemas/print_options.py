"""Cost comparisons for tested G-code revisions on one printer."""

from typing import Literal

from pydantic import BaseModel, Field

from app.db.models import PrinterStatus
from app.schemas.feed_assignments import PlateFilamentRead

PrintCostBasis = Literal["material", "machine_and_material"]
MaterialCostSource = Literal["filament_profile", "slicer"]
PrintOptionExclusion = Literal[
    "format_unsupported",
    "plate_selection_required",
    "compatibility_unknown",
    "compatibility_mismatch",
    "cost_unknown",
]


class PrintOption(BaseModel):
    file_id: int
    filename: str
    plate_index: int | None
    estimated_time_s: int | None
    filament_g: float | None
    material_source: MaterialCostSource
    material_cost: float
    machine_cost: float | None
    estimated_cost_per_run: float
    color_advisories: tuple[str, ...]
    filaments: list[PlateFilamentRead] = Field(default_factory=list)


class PrintOptionsRead(BaseModel):
    model_id: int
    # The Design Version whose Revisions were ranked; None for a Model
    # without versions, which has none.
    design_version_id: int | None
    printer_id: int
    printer_status: PrinterStatus
    currency: str
    cost_basis: PrintCostBasis
    known_good_revisions: int
    matching_revisions: int
    excluded: dict[PrintOptionExclusion, int]
    options: list[PrintOption]
