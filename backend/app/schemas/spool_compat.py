"""Spoolman wire units for local inventory clients."""

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.instants import StoredUtcInstant


class WeightUse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    use_weight: float = Field(gt=0, le=1_000_000, allow_inf_nan=False)


class LengthUse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    use_length: float = Field(gt=0, le=1_000_000_000, allow_inf_nan=False)


class SpoolVendor(BaseModel):
    name: str


class SpoolFilament(BaseModel):
    id: int
    registered: StoredUtcInstant
    name: str
    material: str
    vendor: SpoolVendor | None
    color_hex: str | None
    diameter: float | None
    density: float | None
    weight: float
    spool_weight: float | None
    external_id: str | None


class SpoolRecord(BaseModel):
    id: int
    registered: StoredUtcInstant
    filament: SpoolFilament
    initial_weight: float
    spool_weight: float | None
    remaining_weight: float
    used_weight: float
    remaining_length: float | None
    used_length: float | None
    archived: bool
    location: str | None
    price: float | None
    lot_nr: str | None
    comment: str | None
    extra: dict[str, str]
