"""Wire contract of the filament inventory PrintStash keeps itself."""

import json
from datetime import date
from decimal import Decimal
from enum import StrEnum
from math import isfinite, pi
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.db.integer_range import MAX_INTEGER
from app.db.models.local_spools import InventoryFieldKind, SpoolMovementKind
from app.schemas.instants import StoredUtcInstant

MAX_GRAMS = 1_000_000
_PRINTABLE = r"^[^\x00-\x1f\x7f]+$"

Label = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=200, pattern=_PRINTABLE
    ),
]
Material = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=64, pattern=_PRINTABLE
    ),
]
NfcUid = Annotated[str, StringConstraints(pattern=r"^[a-fA-F0-9]{14}$", to_lower=True)]
ColorHex = Annotated[str, StringConstraints(pattern=r"^[0-9A-Fa-f]{6}$")]
Grams = Annotated[Decimal, Field(ge=0, le=MAX_GRAMS, decimal_places=3)]
StartingGrams = Annotated[Decimal, Field(gt=0, le=MAX_GRAMS, decimal_places=3)]
SignedGrams = Annotated[Decimal, Field(ge=-MAX_GRAMS, le=MAX_GRAMS, decimal_places=3)]
Revision = Annotated[int, Field(strict=True, gt=0, le=MAX_INTEGER)]


class InventorySource(StrEnum):
    LOCAL = "local"
    UNCONFIGURED = "unconfigured"
    SPOOLMAN = "spoolman"


class CustomFieldType(StrEnum):
    NUMBER = "number"
    DATE = "date"
    BOOLEAN = "boolean"


def scalar_type(raw: str) -> CustomFieldType | None:
    if len(raw.strip()) > 200:
        return None
    try:
        value = json.loads(raw)
    except ValueError, RecursionError:
        return None
    if isinstance(value, bool):
        return CustomFieldType.BOOLEAN
    if isinstance(value, (int, float)) and isfinite(value):
        return CustomFieldType.NUMBER
    return None


class RollProperties(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    product_id: Label | None = None
    diameter_mm: float | None = Field(default=None, ge=0.1, le=10, allow_inf_nan=False)
    density_g_cm3: float | None = Field(
        default=None, ge=0.01, le=30, allow_inf_nan=False
    )
    price: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    purchased_on: date | None = None
    opened_on: date | None = None
    lot: Label | None = None
    notes: str | None = Field(default=None, max_length=4000)


class CustomFields(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    extra: dict[Label, Label] = Field(default_factory=dict, max_length=32)

    extra_types: dict[Label, CustomFieldType] = Field(
        default_factory=dict, max_length=32, exclude_if=lambda kinds: not kinds
    )

    @field_validator("extra", "extra_types", mode="before")
    @classmethod
    def unique_names(cls, value: object) -> object:
        if isinstance(value, dict):
            names = [name.strip() for name in value if isinstance(name, str)]
            if len(names) != len(set(names)):
                raise ValueError("Custom field names must be distinct")
        return value

    @model_validator(mode="after")
    def validate_custom_values(self) -> Self:
        for name, kind in self.extra_types.items():
            raw = self.extra.get(name)
            if raw is None:
                raise ValueError("Missing custom field value")
            if kind == CustomFieldType.DATE:
                if date.fromisoformat(raw).isoformat() != raw:
                    raise ValueError("Expected YYYY-MM-DD")
            elif scalar_type(raw) != kind:
                raise ValueError(f"Expected a JSON {kind}")
        return self

    def encoded_fields(self) -> dict[str, str]:
        return {
            key: value
            if self.extra_types.get(key)
            in (CustomFieldType.BOOLEAN, CustomFieldType.NUMBER)
            else json.dumps(value)
            for key, value in self.extra.items()
        }


class SpoolSpecifications(CustomFields, RollProperties):
    """Keep the original property order for previously recorded opening requests."""

    def length_m(self, grams: float) -> float | None:
        if self.density_g_cm3 is None or self.diameter_mm is None:
            return None
        return round(grams / (self.density_g_cm3 * pi * (self.diameter_mm / 2) ** 2), 3)


class LocalSpoolRead(BaseModel):
    pending_nfc_uid: NfcUid | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    nfc_uid: NfcUid | None = Field(default=None, exclude_if=lambda value: value is None)
    in_progress_g: float | None = None
    label_ref: str
    id: int
    revision: int
    name: str
    material: str
    color_hex: str | None
    vendor: str | None
    remaining_m: float | None
    specifications: SpoolSpecifications | None = None
    location: str | None
    tare_g: float | None
    initial_g: float
    remaining_g: float
    archived: bool


class ManufacturerCreate(BaseModel):
    custom_fields: CustomFields | None = None
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: Label
    tare_g: Grams | None
    notes: str | None = Field(max_length=4000)


class ManufacturerUpdate(ManufacturerCreate):
    revision: Revision


class ManufacturerRead(BaseModel):
    custom_fields: CustomFields | None = Field(
        default=None, exclude_if=lambda fields: fields is None
    )
    id: UUID
    revision: Revision
    name: Label
    tare_g: float | None
    notes: str | None


class FieldDefinitionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Label
    kind: InventoryFieldKind


class FieldDefinitionRead(FieldDefinitionCreate):
    id: UUID


class InventoryRead(BaseModel):
    field_definitions: list[FieldDefinitionRead] = Field(
        default_factory=list, exclude_if=lambda rows: not rows
    )
    manufacturers: list[ManufacturerRead] = Field(
        default_factory=list, exclude_if=lambda rows: not rows
    )
    source: InventorySource
    spools: list[LocalSpoolRead] = Field(
        description="Rolls kept by PrintStash, archived ones included. Empty while "
        "Spoolman is the source: its rolls are read from /spoolman/spools."
    )


class SpoolMovementRead(BaseModel):
    id: int
    kind: SpoolMovementKind
    delta_g: float
    balance_g: float
    reason: str
    created_at: StoredUtcInstant


class LocalPrintUsage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    spool_id: Revision
    revision: Revision
    label_ref: str = Field(pattern=r"^[a-f0-9]{32}$")
    grams: StartingGrams


class SpoolCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation_id: UUID
    name: Label
    material: Material
    color_hex: ColorHex | None = None
    vendor: Label | None = None
    specifications: SpoolSpecifications | None = None
    location: Label | None = None
    tare_g: Grams | None = None
    initial_g: StartingGrams
    remaining_g: Grams

    @model_validator(mode="after")
    def remaining_within_starting(self) -> Self:
        if self.remaining_g > self.initial_g:
            raise ValueError("Remaining weight must not exceed the starting weight")
        return self


class SpoolUpdate(BaseModel):
    """Only the sent fields change. Weight changes go through a weighing."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    revision: Revision
    name: Label | None = None
    material: Material | None = None
    color_hex: ColorHex | None = None
    vendor: Label | None = None
    specifications: SpoolSpecifications | None = None
    location: Label | None = None
    tare_g: Grams | None = None
    archived: bool | None = None
    nfc_uid: NfcUid | None = None

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        changes = self.model_fields_set - {"revision"}
        if not changes:
            raise ValueError("Provide at least one change")
        if any(
            getattr(self, field) is None
            for field in changes & {"name", "material", "archived"}
        ):
            raise ValueError("name, material and archived do not accept null")
        return self


class SpoolWeigh(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    revision: Revision
    operation_id: UUID
    kind: Literal[
        SpoolMovementKind.GROSS, SpoolMovementKind.NET, SpoolMovementKind.ADJUST
    ]
    grams: SignedGrams = Field(
        description="Scale reading for gross, filament alone for net, signed change "
        "for adjust."
    )
    reason: Label

    @model_validator(mode="after")
    def grams_match_kind(self) -> Self:
        if self.kind is SpoolMovementKind.ADJUST:
            if self.grams == 0:
                raise ValueError("An adjustment must change the balance")
        elif self.grams < 0:
            raise ValueError("A measured weight must not be negative")
        return self


class CatalogProduct(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: Label
    vendor: Label
    material: Material
    name: Label
    diameter_mm: float = Field(ge=0.1, le=10)
    density_g_cm3: float = Field(ge=0.01, le=30)
    initial_g: float = Field(gt=0, le=MAX_GRAMS)
    tare_g: float | None = Field(ge=0, le=MAX_GRAMS)
    colors: tuple[
        Annotated[str, StringConstraints(pattern=r"^[0-9A-F]{6}([0-9A-F]{2})?$")], ...
    ] = Field(min_length=1)
    spool_type: Literal["plastic", "cardboard", "metal"] | None
    extruder_temp: int | None
    bed_temp: int | None
    finish: Literal["glossy", "matte"] | None


class CatalogPage(BaseModel):
    total: int
    products: list[CatalogProduct]
