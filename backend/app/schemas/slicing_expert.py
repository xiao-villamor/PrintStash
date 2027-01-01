"""Sparse process controls bounded separately from the required slicing settings."""

from typing import Annotated, Literal

from pydantic import ConfigDict, Field, StrictBool, StrictFloat, StrictInt, with_config
from typing_extensions import TypedDict

Percent = Annotated[StrictInt, Field(ge=0, le=100)]
Flow = Annotated[StrictInt, Field(ge=1, le=100)]
SupportFilament = Annotated[StrictInt, Field(ge=0, le=4)]
InterfaceLayers = Annotated[StrictInt, Field(ge=0, le=10)]
FirstLayer = Annotated[StrictFloat, Field(ge=0.08, le=0.4, multiple_of=0.01)]
Thickness = Annotated[StrictFloat, Field(ge=0, le=10, multiple_of=0.01)]
Clearance = Annotated[StrictFloat, Field(ge=0, le=2, multiple_of=0.01)]
Acceleration = Annotated[StrictInt, Field(ge=100, le=20000)]
Speed = Annotated[StrictInt, Field(ge=1, le=400)]
Surface = Literal["monotonicline", "monotonic", "rectilinear", "concentric"]
AccelerationLimit = Annotated[StrictInt, Field(ge=100, le=20000)]
FirstLayerLimits = tuple[FirstLayer, FirstLayer]


@with_config(ConfigDict(extra="forbid", allow_inf_nan=False))
class ExpertSettings(TypedDict, total=False):
    initial_layer_print_height: FirstLayer
    initial_layer_infill_speed: Speed
    initial_layer_acceleration: Acceleration
    close_fan_the_first_x_layers: Annotated[StrictInt, Field(ge=0, le=50)]
    fan_min_speed: Percent
    fan_max_speed: Percent
    overhang_fan_speed: Percent
    top_shell_thickness: Thickness
    bottom_shell_thickness: Thickness
    top_surface_pattern: Surface
    bottom_surface_pattern: Surface
    top_surface_speed: Speed
    default_acceleration: Acceleration
    outer_wall_acceleration: Acceleration
    inner_wall_acceleration: Acceleration | Annotated[StrictInt, Field(ge=0, le=0)]
    support_filament: SupportFilament
    support_interface_filament: SupportFilament
    support_on_build_plate_only: StrictBool
    support_top_z_distance: Clearance
    support_bottom_z_distance: Clearance
    support_object_xy_distance: Annotated[
        StrictFloat, Field(ge=0, le=5, multiple_of=0.01)
    ]
    support_interface_top_layers: InterfaceLayers
    support_interface_bottom_layers: InterfaceLayers
    support_speed: Speed
    support_interface_speed: Speed
    ironing_type: Literal["no ironing", "top", "topmost", "solid"]
    ironing_flow: Flow
    ironing_spacing: Annotated[StrictFloat, Field(ge=0.05, le=1, multiple_of=0.01)]
    ironing_speed: Annotated[StrictInt, Field(ge=1, le=200)]


def compatible(
    values: ExpertSettings,
    *,
    first_layer: FirstLayerLimits | None = None,
    acceleration: int | None = None,
) -> bool:
    if values.get("fan_min_speed", 0) > values.get("fan_max_speed", 100):
        return False
    if first_layer is not None:
        lower, upper = first_layer
        if not lower <= values.get("initial_layer_print_height", lower) <= upper:
            return False
    return (
        acceleration is None
        or max(
            values.get("initial_layer_acceleration", 0),
            values.get("default_acceleration", 0),
            values.get("outer_wall_acceleration", 0),
            values.get("inner_wall_acceleration", 0),
        )
        <= acceleration
    )
