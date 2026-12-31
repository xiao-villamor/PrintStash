"""Contract for explicit project filament-to-feed selections."""

from pydantic import BaseModel, ConfigDict, Field


class FeedSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filament_index: int = Field(ge=0, lt=256)
    slot_key: str = Field(min_length=1, max_length=64)
    expected_material: str = Field(min_length=1, max_length=128)
    expected_color: str = Field(pattern=r"^#[0-9A-Fa-f]{6}$")
    expected_tray_uuid: str | None = Field(default=None, max_length=128)


class FeedAssignmentRead(FeedSelection):
    model_config = ConfigDict(extra="ignore")
    spool_replaced: bool
    printer_estimated_usage_pct_points: float | None = None


class PlateFilamentRead(BaseModel):
    tool_index: int
    material_type: str | None
    color_hex: str | None
    used_g: float | None
