from __future__ import annotations

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.db.models import (
    MaterialPresenceBasis,
    MaterialSlotState,
    MaterialSource,
)
from app.schemas.instants import UtcInstant, VersionInstant
from app.schemas.print_spools import SpoolSelectionTarget

MAX_MANUAL_TOOLS = 16
MAX_MANUAL_SLOTS = 64
MaterialKey = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]

CompatibilityConfirmation = Annotated[
    str, StringConstraints(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
]


class MaterialToolWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_key: MaterialKey
    label: str = Field(min_length=1, max_length=128)
    nozzle_diameter_mm: float | None = Field(default=None, gt=0, le=5)


class MaterialNozzleWrite(BaseModel):
    """Update tool0's diameter in merge mode without changing its manual label."""

    model_config = ConfigDict(extra="forbid")

    tool_key: Literal["tool0"]
    nozzle_diameter_mm: float | None = Field(gt=0, le=5)


class MaterialSlotWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slot_key: MaterialKey
    label: str = Field(min_length=1, max_length=128)
    tool_key: MaterialKey | None = None
    state: MaterialSlotState = MaterialSlotState.UNKNOWN
    material_type: str | None = Field(default=None, max_length=64)
    material_brand: str | None = Field(default=None, max_length=128)
    color_hex: str | None = Field(default=None, max_length=16)
    spool_id: int | None = Field(default=None, gt=0)
    spool_name: str | None = Field(default=None, max_length=256)
    spool_filament_id: int | None = Field(default=None, gt=0)
    spool_selection_target: SpoolSelectionTarget | None = None

    @field_validator("color_hex")
    @classmethod
    def validate_color(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        cleaned = value.strip().upper()
        if not cleaned.startswith("#"):
            cleaned = f"#{cleaned}"
        if len(cleaned) != 7 or any(
            char not in "#0123456789ABCDEF" for char in cleaned
        ):
            raise ValueError("material_color_invalid")
        return cleaned


class ManualMaterialStateUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_updated_at: VersionInstant | None = None
    mode: Literal["replace", "merge"] = "replace"
    tools: list[MaterialToolWrite | MaterialNozzleWrite] = Field(
        default_factory=list, max_length=MAX_MANUAL_TOOLS
    )
    slots: list[MaterialSlotWrite] = Field(
        default_factory=list, max_length=MAX_MANUAL_SLOTS
    )
    removed_slot_keys: list[MaterialKey] = Field(
        default_factory=list, max_length=MAX_MANUAL_SLOTS
    )

    @model_validator(mode="after")
    def _nozzle_write_requires_merge(self) -> ManualMaterialStateUpdate:
        if self.mode != "merge" and any(
            isinstance(tool, MaterialNozzleWrite) for tool in self.tools
        ):
            raise ValueError("material_nozzle_write_requires_merge")
        return self


class MaterialToolRead(BaseModel):
    tool_key: str
    label: str
    nozzle_diameter_mm: float | None = None
    source: MaterialSource
    observed_at: UtcInstant | None = None
    stale: bool = False


class MaterialSlotRead(BaseModel):
    slot_key: str
    label: str
    tool_key: str | None = None
    state: MaterialSlotState
    presence_basis: MaterialPresenceBasis = Field(
        default=MaterialPresenceBasis.UNKNOWN,
        description=(
            "What the state rests on: a sensor, the spool's tag, what a person "
            "declared, or unknown."
        ),
    )
    source: MaterialSource
    confidence: Literal["operator_set", "provider_reported", "externally_tracked"]
    material_type: str | None = None
    material_brand: str | None = None
    color_hex: str | None = None
    tray_uuid: str | None = None
    tray_info_idx: str | None = None
    remain_percent: float | None = None
    spool_id: int | None = None
    spool_name: str | None = None
    spool_filament_id: int | None = None
    external_spool_id: int | None = Field(
        default=None,
        description=(
            "Spool number reported by Moonraker or a material station, or recorded "
            "by FilaMan for a QIDI Box slot. Inventory is unverified."
        ),
    )
    observed_at: UtcInstant | None = None
    stale: bool = False


class PrinterMaterialStateRead(BaseModel):
    printer_id: int
    updated_at: UtcInstant
    provider_sync_enabled: bool
    tools: list[MaterialToolRead]
    slots: list[MaterialSlotRead]


class CompatibilityPrinterRead(BaseModel):
    printer_id: int
    verdict: Literal["compatible", "mismatch", "unknown"]
    reasons: list[str] = Field(default_factory=list)
    missing_materials: list[str] = Field(default_factory=list)
    color_advisories: list[str] = Field(default_factory=list)
    compatibility_confirmation: CompatibilityConfirmation | None = None


class CompatibilityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plate_index: int | None = Field(default=None, ge=1)
    file_id: int = Field(gt=0)
    printer_ids: list[int] = Field(min_length=1, max_length=100)


class ArtifactRequirementRead(BaseModel):
    tool_index: int
    material_type: str | None = None
    color_hex: str | None = None


class CompatibilityRead(BaseModel):
    file_id: int
    sliced_for: str | None = Field(
        default=None, description="The machine the G-code names, if it names one."
    )
    requirements: list[ArtifactRequirementRead]
    nozzle_diameter_mm: float | None = None
    printers: list[CompatibilityPrinterRead]
