"""Wire contract of the filament inventory PrintStash keeps itself."""

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.db.integer_range import MAX_INTEGER
from app.db.models.local_spools import SpoolMovementKind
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
ColorHex = Annotated[str, StringConstraints(pattern=r"^[0-9A-Fa-f]{6}$")]
Grams = Annotated[Decimal, Field(ge=0, le=MAX_GRAMS, decimal_places=3)]
StartingGrams = Annotated[Decimal, Field(gt=0, le=MAX_GRAMS, decimal_places=3)]
SignedGrams = Annotated[Decimal, Field(ge=-MAX_GRAMS, le=MAX_GRAMS, decimal_places=3)]
Revision = Annotated[int, Field(strict=True, gt=0, le=MAX_INTEGER)]


class InventorySource(StrEnum):
    LOCAL = "local"
    UNCONFIGURED = "unconfigured"
    SPOOLMAN = "spoolman"


class LocalSpoolRead(BaseModel):
    label_ref: str
    id: int
    revision: int
    name: str
    material: str
    color_hex: str | None
    vendor: str | None
    location: str | None
    tare_g: float | None
    initial_g: float
    remaining_g: float
    archived: bool


class InventoryRead(BaseModel):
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
    location: Label | None = None
    tare_g: Grams | None = None
    archived: bool | None = None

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
