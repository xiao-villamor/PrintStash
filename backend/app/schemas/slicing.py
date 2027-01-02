from __future__ import annotations

from enum import StrEnum
from itertools import pairwise
from typing import Annotated, Literal, Self, TypedDict

from pydantic import (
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
    with_config,
)

from app.db.models.types import SliceStage
from app.schemas import slicing_expert
from app.schemas.instants import UtcInstant
from app.schemas.production_costing import PrinterExpenses
from app.schemas.production_costing import ProjectedCost as SliceCost
from app.schemas.slicing_expert import ExpertSettings, Speed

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
LAYER_HEIGHTS = (0.12, 0.16, 0.20, 0.24, 0.28)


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


WallCount = Annotated[StrictInt, Field(ge=1, le=8)]
InfillDensity = Annotated[StrictInt, Field(ge=0, le=80)]


class SliceSettings(SliceValue):
    layer_height: StrictFloat
    seam_position: SeamPosition
    wall_generator: WallGenerator
    enable_arc_fitting: StrictBool
    wall_loops: WallCount
    top_shell_layers: ShellLayers
    bottom_shell_layers: ShellLayers
    sparse_infill_density: InfillDensity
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

    expert: ExpertSettings | None = Field(
        default=None, exclude_if=lambda edits: not edits
    )

    @field_validator("expert")
    @classmethod
    def compatible_expert(cls, edits: ExpertSettings | None) -> ExpertSettings | None:
        if edits and not slicing_expert.compatible(edits):
            raise ValueError("Check the cooling fan range")
        return edits or None

    @field_validator("layer_height")
    @classmethod
    def supported_height(cls, value: float) -> float:
        if value not in LAYER_HEIGHTS:
            raise ValueError("Unsupported layer height")
        return value


class SliceCapability(StrEnum):
    OBJECT_SETTINGS = "object_settings"
    SUPPORT_PAINT = "support_paint"
    MODIFIERS = "modifiers"
    MULTICOLOR = "multicolor"
    COLOR_PAINT = "color_paint"


MAX_FILAMENTS = 4
FilamentIndex = Annotated[StrictInt, Field(ge=1, le=MAX_FILAMENTS)]
Triangle = Annotated[StrictInt, Field(ge=0, lt=MAX_PLATE_TRIANGLES)]
FilamentWeights = Annotated[tuple[Money, ...], Field(max_length=MAX_FILAMENTS)]
Capabilities = Annotated[
    tuple[SliceCapability, ...], Field(max_length=len(SliceCapability))
]


class FeedSupply(SliceValue):
    feed_id: Name
    spool_id: EntityId | None


class InventorySupply(SliceValue):
    filament_profile_id: EntityId


class FilamentSlot(SliceValue):
    supply: FeedSupply | InventorySupply | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    profile_id: Identifier
    profile_sha256: Digest
    color: str = Field(pattern=r"^#[0-9A-F]{6}$")


@with_config(ConfigDict(extra="forbid"))
class SliceOverrides(TypedDict, total=False):
    wall_loops: WallCount
    top_shell_layers: ShellLayers
    bottom_shell_layers: ShellLayers
    sparse_infill_density: InfillDensity
    sparse_infill_pattern: InfillPattern
    outer_wall_speed: Speed
    inner_wall_speed: Speed


Overrides = Annotated[SliceOverrides, Field(min_length=1)]


class _FaceRange(SliceValue):
    first: Triangle
    last: Triangle

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.first > self.last:
            raise ValueError("Select an inclusive range in triangle order")
        return self


class SupportRange(_FaceRange):
    mode: Literal["enforce", "block"]


class ColorRange(_FaceRange):
    filament: FilamentIndex


class _Box(SliceValue):
    x: Position
    y: Position
    z: Length
    width: Length
    depth: Length
    height: Length

    @model_validator(mode="after")
    def on_plate(self) -> Self:
        if self.z < self.height / 2:
            raise ValueError("A modifier cannot extend below the plate")
        return self


class SettingsBox(_Box):
    kind: Literal["modifier"]
    overrides: Overrides


class GeometryBox(_Box):
    kind: Literal["negative", "support_blocker", "support_enforcer"]


Modifier = Annotated[SettingsBox | GeometryBox, Field(discriminator="kind")]


class PlateObject(SliceValue):
    source: StrictInt = Field(ge=0, lt=MAX_OBJECTS)
    x: Position
    y: Position
    rx: Rotation
    ry: Rotation
    rz: Rotation
    scale: StrictFloat = Field(ge=0.01, le=10000)

    filament: FilamentIndex = Field(default=1, exclude_if=lambda slot: slot == 1)
    overrides: Overrides | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    supports: tuple[SupportRange, ...] = Field(
        default=(), max_length=4096, exclude_if=lambda ranges: not ranges
    )
    colors: tuple[ColorRange, ...] = Field(
        default=(), max_length=4096, exclude_if=lambda ranges: not ranges
    )
    modifiers: tuple[Modifier, ...] = Field(
        default=(), max_length=8, exclude_if=lambda boxes: not boxes
    )

    @model_validator(mode="after")
    def disjoint_faces(self) -> Self:
        for ranges in (self.supports, self.colors):
            if any(left.last >= right.first for left, right in pairwise(ranges)):
                raise ValueError("Paint ranges must be ordered and disjoint")
        return self

    def capabilities(self) -> set[SliceCapability]:
        required = set[SliceCapability]()
        if self.overrides:
            required.add(SliceCapability.OBJECT_SETTINGS)
        if self.supports:
            required.add(SliceCapability.SUPPORT_PAINT)
        if self.colors:
            required.add(SliceCapability.COLOR_PAINT)
        if self.modifiers:
            required.add(SliceCapability.MODIFIERS)
        return required


PlateObjects = Annotated[
    tuple[PlateObject, ...],
    Field(min_length=1, max_length=MAX_OBJECTS),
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


BROWSER_ENGINE_ID = "browser"
ExecutionMode = Literal["desktop", "server", "container", "browser"]


class UnavailableSliceEngine(SliceValue):
    id: Identifier
    label: Name
    execution: ExecutionMode


class SliceEngine(SliceValue):
    label: Name | None = Field(default=None, exclude_if=lambda value: value is None)
    execution: ExecutionMode | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    provider_sha256: Digest | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    capabilities: Capabilities = Field(default=(), exclude_if=lambda items: not items)
    id: Identifier
    name: Name
    version: Name
    binary_sha256: Digest


class SliceProfile(SliceValue):
    expert_defaults: ExpertSettings | None = Field(
        default=None, exclude_if=lambda values: not values
    )
    initial_layer_height_range_mm: slicing_expert.FirstLayerLimits | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    max_acceleration_mm_s2: slicing_expert.AccelerationLimit | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    multicolor: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    palette_compatibility_sha256: Digest | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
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
        default=LAYER_HEIGHTS, min_length=1, max_length=len(LAYER_HEIGHTS)
    )

    def supports_expert(self, edits: ExpertSettings | None) -> bool:
        defaults: ExpertSettings = self.expert_defaults or {}
        if edits and edits.keys() - defaults.keys():
            return False
        return slicing_expert.compatible(
            {**defaults, **(edits or {})},
            first_layer=self.initial_layer_height_range_mm,
            acceleration=self.max_acceleration_mm_s2,
        )

    @model_validator(mode="after")
    def compatible_heights(self) -> Self:
        if self.palette_compatibility_sha256 is not None and not self.multicolor:
            raise ValueError(
                "Only multicolor profiles can declare palette compatibility"
            )
        if self.expert_defaults and any(
            key in self.expert_defaults
            and (not self.multicolor or self.expert_defaults[key] != 0)
            for key in ("support_filament", "support_interface_filament")
        ):
            raise ValueError(
                "Support materials must start on automatic for a multicolor profile"
            )
        if not self.supports_expert(self.defaults.expert):
            raise ValueError("Incompatible expert settings for this printer")
        heights = self.layer_heights_mm
        if (
            heights != tuple(value for value in LAYER_HEIGHTS if value in heights)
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
    provider_sha256: Digest | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    profile_id: Identifier
    profile_sha256: Digest
    settings: SliceSettings
    objects: PlateObjects
    filaments: tuple[FilamentSlot, ...] = Field(
        default=(), max_length=MAX_FILAMENTS, exclude_if=lambda items: not items
    )
    plate_number: PlateNumber = 1
    other_plates: tuple[PlateLayout, ...] = Field(default=(), max_length=MAX_PLATES - 1)
    printer_id: EntityId | None = None
    feed_id: Name | None = None
    spool_id: EntityId | None = None
    filament_profile_id: EntityId | None = None

    def layouts(self) -> tuple[PlateLayout, ...]:
        active = PlateLayout(
            number=self.plate_number, objects=self.objects, settings=self.settings
        )
        return (active, *self.other_plates)

    def required_capabilities(self) -> set[SliceCapability]:
        required = {
            capability
            for layout in self.layouts()
            for obj in layout.objects
            for capability in obj.capabilities()
        }
        if self.filaments:
            required.add(SliceCapability.MULTICOLOR)
        return required

    @model_validator(mode="after")
    def assignments(self) -> Self:
        if self.filaments and (
            self.filaments[0].profile_id != self.profile_id
            or self.filaments[0].profile_sha256 != self.profile_sha256
        ):
            raise ValueError("The first filament must match the selected profile")
        if self.filaments and self.filaments[0].supply:
            raise ValueError("Assign the primary material in the printer settings")
        feeds = {self.feed_id}
        spools = {self.spool_id}
        for item in self.filaments:
            supply = item.supply
            if isinstance(supply, FeedSupply):
                if (
                    self.printer_id is None
                    or supply.feed_id in feeds
                    or (supply.spool_id is not None and supply.spool_id in spools)
                ):
                    raise ValueError("Use a separate loaded feed for each color")
                feeds.add(supply.feed_id)
                spools.add(supply.spool_id)
        count = len(self.filaments) or 1
        total = 0
        for layout in self.layouts():
            edits = layout.settings.expert
            if edits and max(
                edits.get("support_filament", 0),
                edits.get("support_interface_filament", 0),
            ) > (count if layout.settings.enable_support else 0):
                raise ValueError(
                    "Enable supports and choose a filament available on this plate"
                )
            ranges = sum(len(obj.supports) + len(obj.colors) for obj in layout.objects)
            total += ranges
            if ranges > 12_000 or total > 50_000:
                raise ValueError("Project exceeds the paint budget")
            for obj in layout.objects:
                if obj.filament > count or any(
                    face.filament > count for face in obj.colors
                ):
                    raise ValueError("Choose a filament installed on this plate")
                support_box = any(
                    box.kind in {"support_enforcer", "support_blocker"}
                    for box in obj.modifiers
                )
                if (obj.supports or support_box) and not layout.settings.enable_support:
                    raise ValueError("Enable supports before editing their placement")
        return self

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


type ProjectFormat = Literal["3mf", "step"]


class ProjectIdentity(SliceValue):
    model_id: Annotated[int, Field(gt=0, le=2**63 - 1)]
    design_version_id: Annotated[int, Field(gt=0, le=2**63 - 1)]
    source_file_id: Annotated[int, Field(gt=0, le=2**63 - 1)]
    source_sha256: Digest
    format: ProjectFormat


class ProjectSource(SliceValue):
    format: ProjectFormat
    warnings: tuple[Identifier, ...] = Field(
        default=(), max_length=16, exclude_if=lambda items: not items
    )
    manifest_sha256: Digest
    parts: tuple[Digest, ...] = Field(min_length=1, max_length=MAX_OBJECTS)
    acknowledged: StrictBool


class SliceInput(SliceValue):
    project: ProjectSource | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    model_id: EntityId
    design_version_id: EntityId
    source_file_id: EntityId
    source_sha256: Digest
    configuration: SliceConfiguration
    extras: tuple[StagedSource, ...] = Field(default=(), max_length=MAX_OBJECTS - 1)

    @model_validator(mode="after")
    def plate_sources(self) -> Self:
        layouts = self.configuration.layouts()
        sources = {obj.source for plate in layouts for obj in plate.objects}
        if self.project is not None:
            if self.extras or max(sources) >= len(self.project.parts):
                raise ValueError("Use only parts in the selected project")
            return self
        if not all(any(obj.source == 0 for obj in plate.objects) for plate in layouts):
            raise ValueError("Use the selected Artifact on every plate")
        if sources != set(range(len(self.extras) + 1)):
            raise ValueError("Use the selected Artifact and every staged source")
        if len({extra.token for extra in self.extras}) != len(self.extras):
            raise ValueError("Use object copies for a repeated source")
        if sum(extra.size_bytes for extra in self.extras) > MAX_PLATE_BYTES:
            raise ValueError("Plate exceeds the mesh budget")
        return self


class MaterialTarget(SliceValue):
    feed: FeedOption | None
    filament: FilamentOption | None

    def selection(self) -> Self:
        if self.feed is None:
            return self
        return self.model_copy(
            update={"feed": self.feed.model_copy(update={"observed_at": None})}
        )


class SliceTarget(MaterialTarget):
    printer_name: Name | None
    printer_profile_id: EntityId | None
    expenses: PrinterExpenses | None


class BrowserOutput(SliceValue):
    sha256: Digest
    warnings: tuple[
        Annotated[
            str,
            StringConstraints(
                min_length=1, max_length=512, pattern=r"^[^\p{Cc}\p{Cf}]+$"
            ),
        ],
        ...,
    ] = Field(max_length=128)


class SlicePlan(SliceInput):
    client_output: BrowserOutput | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    additional_materials: tuple[MaterialTarget, ...] = Field(
        default=(),
        max_length=MAX_FILAMENTS - 1,
        exclude_if=lambda items: not items,
    )
    engine: SliceEngine
    profile: SliceProfile
    warnings: tuple[str, ...]
    currency: str = Field(pattern="^[A-Z]{3}$")
    target: SliceTarget | None = None

    def selection(self) -> Self:
        """A feed refresh alone cannot change what the operator approved."""
        return self.model_copy(
            update={
                "target": self.target.selection() if self.target else None,
                "additional_materials": tuple(
                    item.selection() for item in self.additional_materials
                ),
            }
        )

    @model_validator(mode="after")
    def selected_profile(self) -> Self:
        if self.client_output is not None and self.engine.execution != "browser":
            raise ValueError("Only browser requests accept client output")
        if len(self.additional_materials) != max(
            0, len(self.configuration.filaments) - 1
        ):
            raise ValueError(
                "Record a material assignment for every additional filament"
            )
        if (
            self.configuration.engine_id != self.engine.id
            or (
                self.configuration.provider_sha256 is not None
                and self.configuration.provider_sha256 != self.engine.provider_sha256
            )
            or self.configuration.profile_id != self.profile.id
            or self.configuration.profile_sha256 != self.profile.sha256
        ):
            raise ValueError("Plan differs from selected engine or profile")
        return self


class SliceResult(SliceValue):
    filament_grams: FilamentWeights = Field(
        default=(), exclude_if=lambda weights: not weights
    )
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


class ObjectField(StrEnum):
    WALLS = "wall_loops"
    TOP = "top_shell_layers"
    BOTTOM = "bottom_shell_layers"
    INFILL = "sparse_infill_density"
    PATTERN = "sparse_infill_pattern"
    OUTER_SPEED = "outer_wall_speed"
    INNER_SPEED = "inner_wall_speed"
    FILAMENT = "filament"
    SUPPORTS = "supports"
    COLORS = "colors"
    MODIFIERS = "modifiers"


ObjectNumber = Annotated[StrictInt, Field(ge=1, le=MAX_OBJECTS)]


class PlacementPair(SliceValue):
    previous_number: ObjectNumber | None
    number: ObjectNumber | None

    @model_validator(mode="after")
    def identifies_an_object(self) -> Self:
        if self.previous_number is None and self.number is None:
            raise ValueError("A placement must refer to at least one object")
        return self


class ObjectChange(SliceValue):
    previous_number: ObjectNumber | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    number: ObjectNumber
    fields: tuple[ObjectField, ...] = Field(min_length=1)


class SliceComparison(SliceValue):
    left: SliceStatus
    right: SliceStatus
    changed_settings: tuple[str, ...]
    changed_objects: tuple[ObjectChange, ...]
    artifact_changed: bool = Field(
        description="The source Model, Design Version, Artifact or recorded file digest differs."
    )
    source_changed: bool = Field(
        description="The set of source meshes on the selected plate differs."
    )
    profile_changed: bool
    placement_changed: bool
    placement_pairs: tuple[PlacementPair, ...] = Field(max_length=MAX_OBJECTS * 2)
    seconds_delta: float
    grams_delta: float
    filament_grams_delta: tuple[float, ...] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    cost_delta: float | None


class SlicingEngines(SliceValue):
    unavailable: tuple[UnavailableSliceEngine, ...] = Field(
        default=(), exclude_if=lambda items: not items
    )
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


class BrowserSubmission(BrowserOutput):
    submission: SubmitSlice

    def receipt(self) -> BrowserOutput:
        return BrowserOutput(sha256=self.sha256, warnings=self.warnings)


class SaveSlice(SliceValue):
    revision_label: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=70)
        ]
        | None
    )
