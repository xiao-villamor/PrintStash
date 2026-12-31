"""What a slicer shows beside the plate about the parts lying on it."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.db.models import FileRevisionStatus
from app.schemas.instants import UtcInstant


class PrintCountsRead(BaseModel):
    """How the prints ended, corrected by the reviews people gave them."""

    completed: int = Field(default=0, ge=0)
    failed: int = Field(default=0, ge=0)
    cancelled: int = Field(default=0, ge=0)


class PlateRevisionRead(BaseModel):
    """One sliced Revision with the settings a person would repeat."""

    file_id: int
    revision_number: int
    revision_label: str | None
    revision_status: FileRevisionStatus | None
    revision_notes: str | None
    is_recommended: bool
    same_design: bool = Field(
        description="Whether it was sliced from the Design Version on the plate."
    )
    uploaded_at: UtcInstant
    printer_model: str | None
    nozzle_diameter_mm: float | None
    layer_height_mm: float | None
    infill_percent: float | None
    wall_loops: int | None
    support_material: bool | None
    nozzle_temperature_c: float | None
    bed_temperature_c: float | None
    material_type: str | None
    material_brand: str | None
    estimated_time_s: int | None
    filament_weight_g: float | None
    prints: PrintCountsRead | None = Field(
        description="Null for people who may not see print history."
    )
    has_project: bool


class PlateModelRead(BaseModel):
    id: int
    name: str
    collection_label: str | None
    revision_count: int
    prints: PrintCountsRead | None = Field(
        description="Over every Revision; null for people who may not see it."
    )
    revisions: list[PlateRevisionRead] = Field(
        description="The most useful Revisions first, a bounded number of them."
    )


class PlatePartMatched(BaseModel):
    match: Literal["matched"] = "matched"
    name: str | None = None
    file_id: int | None = None
    model: PlateModelRead


class PlatePartUnmatched(BaseModel):
    """``ambiguous`` when several Models hold a file with this name."""

    match: Literal["ambiguous", "not_found"]
    name: str | None = None
    file_id: int | None = None


class PlateHistoryRead(BaseModel):
    parts: list[PlatePartMatched | PlatePartUnmatched] = Field(
        description="One answer for each requested file, then for each name."
    )
