from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StrictFloat,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.db.models.types import SliceStage
from app.schemas.instants import UtcInstant
from app.schemas.production_costing import PrinterExpenses
from app.schemas.production_costing import ProjectedCost as SliceCost

Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Identifier = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
]
EntityId = Annotated[StrictInt, Field(gt=0, le=2**63 - 1)]
Name = Annotated[
    str, StringConstraints(min_length=1, max_length=256, pattern=r"^[^\x00-\x1f\x7f]+$")
]
Position = Annotated[StrictFloat, Field(ge=-1000, le=1000)]
BedOrigin = Annotated[StrictFloat, Field(ge=-2100, le=2100)]
BedCoordinate = Annotated[StrictFloat, Field(ge=-4000, le=4000)]
Rotation = Annotated[StrictFloat, Field(ge=-36000, le=36000)]
Speed = Annotated[StrictInt, Field(ge=1, le=400)]
ShellLayers = Annotated[StrictInt, Field(ge=0, le=20)]
Length = Annotated[StrictFloat, Field(gt=0, le=10000)]
Money = Annotated[StrictFloat, Field(ge=0)]
MAX_SETTINGS_BYTES = 4 * 1024**2
MAX_GCODE_BYTES = 256 * 1024**2
MAX_SOURCE_BYTES = 50 * 1024**2
MAX_PLATE_TRIANGLES = 2_000_000
MAX_PLATE_BYTES = 84 + 50 * MAX_PLATE_TRIANGLES
MAX_OBJECTS = 16
MAX_PLATES = 16
PlateNumber = Annotated[StrictInt, Field(ge=1, le=MAX_PLATES)]
_LAYER_HEIGHTS = (0.12, 0.16, 0.20, 0.24, 0.28)


class SliceValue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class SeamPosition(StrEnum):
    ALIGNED = "aligned"
    NEAREST = "nearest"
    RANDOM = "random"
    BACK = "back"


class WallGenerator(StrEnum):
    CLASSIC = "classic"
    ARACHNE = "arachne"


class InfillPattern(StrEnum):
    CROSSHATCH = "crosshatch"
    GRID = "grid"
    GYROID = "gyroid"
    RECTILINEAR = "rectilinear"
    HONEYCOMB = "honeycomb"


class SupportType(StrEnum):
    TREE = "tree(auto)"
    NORMAL = "normal(auto)"


class BrimType(StrEnum):
    AUTOMATIC = "auto_brim"
    NONE = "no_brim"
    OUTER = "outer_only"
    INNER = "inner_only"


class SliceSettings(SliceValue):
    layer_height: StrictFloat
    seam_position: SeamPosition
    wall_generator: WallGenerator
    enable_arc_fitting: StrictBool
    wall_loops: StrictInt = Field(ge=1, le=8)
    top_shell_layers: ShellLayers
    bottom_shell_layers: ShellLayers
    sparse_infill_density: StrictInt = Field(ge=0, le=80)
    sparse_infill_pattern: InfillPattern
    initial_layer_speed: Speed
    outer_wall_speed: Speed
    inner_wall_speed: Speed
    sparse_infill_speed: Speed
    enable_support: StrictBool
    support_type: SupportType
    support_threshold_angle: StrictInt = Field(ge=0, le=90)
    brim_type: BrimType
    brim_width: StrictFloat = Field(ge=0, le=30)
    skirt_loops: StrictInt = Field(ge=0, le=20)

    @field_validator("layer_height")
    @classmethod
    def supported_height(cls, value: float) -> float:
        if value not in _LAYER_HEIGHTS:
            raise ValueError("Unsupported layer height")
        return value


class PlateObject(SliceValue):
    source: StrictInt = Field(ge=0, lt=MAX_OBJECTS)
    x: Position
    y: Position
    rx: Rotation
    ry: Rotation
    rz: Rotation
    scale: StrictFloat = Field(ge=0.01, le=10000)


def _library_source(objects: tuple[PlateObject, ...]) -> tuple[PlateObject, ...]:
    if not any(obj.source == 0 for obj in objects):
        raise ValueError("Use the selected Artifact on every plate")
    return objects


PlateObjects = Annotated[
    tuple[PlateObject, ...],
    Field(min_length=1, max_length=MAX_OBJECTS),
    AfterValidator(_library_source),
]


class PlateLayout(SliceValue):
    number: PlateNumber
    objects: PlateObjects
    settings: SliceSettings


class BedExclusion(SliceValue):
    left: BedCoordinate
    front: BedCoordinate
    right: BedCoordinate
    back: BedCoordinate

    @model_validator(mode="after")
    def positive_area(self) -> Self:
        if self.left >= self.right or self.front >= self.back:
            raise ValueError("An excluded region must have positive width and depth")
        return self


class PrintBed(SliceValue):
    width: Length
    depth: Length
    height: Length
    origin_x: BedOrigin = 0.0
    origin_y: BedOrigin = 0.0
    exclusions: tuple[BedExclusion, ...] = Field(default=(), max_length=48)


class SliceEngine(SliceValue):
    id: Identifier
    name: Name
    version: Name
    binary_sha256: Digest


class SliceProfile(SliceValue):
    id: Identifier
    sha256: Digest
    machine: Name
    machine_model: Name
    nozzle_mm: Length
    initial_layer_height_mm: Length
    filament: Name
    filament_diameter_mm: Length
    material: Name
    process: Name
    bed: PrintBed
    skirt_distance_mm: StrictFloat | None = Field(default=None, ge=0, lt=1000)
    defaults: SliceSettings
    layer_heights_mm: tuple[StrictFloat, ...] = Field(
        default=_LAYER_HEIGHTS, min_length=1, max_length=len(_LAYER_HEIGHTS)
    )

    @model_validator(mode="after")
    def compatible_heights(self) -> Self:
        heights = self.layer_heights_mm
        if (
            heights != tuple(value for value in _LAYER_HEIGHTS if value in heights)
            or self.defaults.layer_height not in heights
        ):
            raise ValueError("Invalid layer heights for the selected nozzle")
        return self


class FeedOption(SliceValue):
    id: Name
    label: Name
    material: Name
    spool_id: EntityId | None
    spool_name: str | None
    observed_at: UtcInstant | None
    stale: bool


class PrinterOption(SliceValue):
    id: EntityId
    name: Name
    model: Name
    profile_ids: tuple[Identifier, ...]
    feeds: tuple[FeedOption, ...]


class FilamentOption(SliceValue):
    id: EntityId
    name: Name
    material: Name
    cost_per_kg: Money | None


class StagedSource(SliceValue):
    token: str = Field(pattern=r"^[a-f0-9]{32}$")
    filename: Name
    size_bytes: StrictInt = Field(gt=0, le=MAX_SOURCE_BYTES)
    sha256: Digest


class SliceConfiguration(SliceValue):
    engine_id: Identifier
    profile_id: Identifier
    profile_sha256: Digest
    settings: SliceSettings
    objects: PlateObjects
    plate_number: PlateNumber = 1
    other_plates: tuple[PlateLayout, ...] = Field(default=(), max_length=MAX_PLATES - 1)
    printer_id: EntityId | None = None
    feed_id: Name | None = None
    spool_id: EntityId | None = None
    filament_profile_id: EntityId | None = None

    @model_validator(mode="after")
    def distinct_plates(self) -> Self:
        others = {plate.number for plate in self.other_plates}
        if self.plate_number in others or len(others) != len(self.other_plates):
            raise ValueError("Use a distinct number for each plate")
        return self

    @model_validator(mode="after")
    def material_assignment(self) -> Self:
        if self.spool_id is not None and self.feed_id is None:
            raise ValueError("Select the feed holding this spool")
        if self.feed_id is not None and (
            self.printer_id is None or self.filament_profile_id is not None
        ):
            raise ValueError(
                "Select one loaded feed on a printer or one inventory profile"
            )
        return self


class SliceInput(SliceValue):
    model_id: EntityId
    design_version_id: EntityId
    source_file_id: EntityId
    source_sha256: Digest
    configuration: SliceConfiguration
    extras: tuple[StagedSource, ...] = Field(default=(), max_length=MAX_OBJECTS - 1)

    @model_validator(mode="after")
    def plate_sources(self) -> Self:
        sources = {obj.source for obj in self.configuration.objects}
        for plate in self.configuration.other_plates:
            sources.update(obj.source for obj in plate.objects)
        if sources != set(range(len(self.extras) + 1)):
            raise ValueError("Use the selected Artifact and every staged source")
        if len({extra.token for extra in self.extras}) != len(self.extras):
            raise ValueError("Use object copies for a repeated source")
        if sum(extra.size_bytes for extra in self.extras) > MAX_PLATE_BYTES:
            raise ValueError("Plate exceeds the mesh budget")
        return self


class SliceTarget(SliceValue):
    printer_name: Name | None
    printer_profile_id: EntityId | None
    expenses: PrinterExpenses | None
    feed: FeedOption | None
    filament: FilamentOption | None


class SlicePlan(SliceInput):
    engine: SliceEngine
    profile: SliceProfile
    warnings: tuple[str, ...]
    currency: str = Field(pattern="^[A-Z]{3}$")
    target: SliceTarget | None = None

    def selection(self) -> Self:
        """A feed refresh alone cannot change what the operator approved."""
        if self.target is None or self.target.feed is None:
            return self
        feed = self.target.feed.model_copy(update={"observed_at": None})
        target = self.target.model_copy(update={"feed": feed})
        return self.model_copy(update={"target": target})

    @model_validator(mode="after")
    def selected_profile(self) -> Self:
        if (
            self.configuration.engine_id != self.engine.id
            or self.configuration.profile_id != self.profile.id
            or self.configuration.profile_sha256 != self.profile.sha256
        ):
            raise ValueError("Plan differs from selected engine or profile")
        return self


class SliceResult(SliceValue):
    sha256: Digest
    seconds: StrictFloat = Field(gt=0, le=60_000_000)
    grams: StrictFloat = Field(gt=0, le=1_000_000)
    layers: StrictInt = Field(gt=0, le=1_000_000)
    filament_cost: Money
    cost: SliceCost
    warnings: tuple[str, ...]


class SliceOutcome(SliceValue):
    result: SliceResult
    effective_settings: dict[str, JsonValue]


class SliceSummary(SliceValue):
    id: Identifier
    model_id: EntityId
    design_version_id: EntityId
    source_file_id: EntityId
    stage: SliceStage
    created_at: UtcInstant
    revision_file_id: EntityId | None
    error: str | None
    result: SliceResult | None


class SliceHistoryEntry(SliceSummary):
    material: Name
    settings: SliceSettings
    plate_number: PlateNumber
    plate_count: PlateNumber


class SliceHistoryPage(SliceValue):
    items: tuple[SliceHistoryEntry, ...]
    next_cursor: Identifier | None


class SliceStatus(SliceSummary):
    plan: SlicePlan
    job_id: str | None


class SliceComparison(SliceValue):
    left: SliceStatus
    right: SliceStatus
    changed_settings: tuple[str, ...]
    source_changed: bool
    profile_changed: bool
    placement_changed: bool
    seconds_delta: float
    grams_delta: float
    cost_delta: float | None


class SlicingEngines(SliceValue):
    engines: tuple[SliceEngine, ...]
    enabled: bool


class SlicingProfiles(SliceValue):
    profiles: tuple[SliceProfile, ...]
    printers: tuple[PrinterOption, ...]
    filaments: tuple[FilamentOption, ...]


class SliceValidation(SliceValue):
    plan: SlicePlan
    validation_token: str


class SubmitSlice(SliceValue):
    input: SliceInput
    validation_token: str = Field(min_length=1, max_length=2048)
    idempotency_key: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,35}$")


class SaveSlice(SliceValue):
    revision_label: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=70)
        ]
        | None
    )
