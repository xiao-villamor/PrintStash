"""Profile-gated advanced process and cooling values for the plate editor."""

import math
import re
from dataclasses import dataclass

from .settings import Value

_ACCELERATIONS = frozenset(
    {
        "initial_layer_acceleration",
        "default_acceleration",
        "outer_wall_acceleration",
        "inner_wall_acceleration",
    }
)
_FANS = frozenset(
    {
        "close_fan_the_first_x_layers",
        "fan_min_speed",
        "fan_max_speed",
        "overhang_fan_speed",
    }
)
_SPEEDS = frozenset(
    {
        "initial_layer_infill_speed",
        "top_surface_speed",
        "support_speed",
        "support_interface_speed",
    }
)
SUPPORT_SELECTORS = ("support_filament", "support_interface_filament")
_INTEGERS = {
    **dict.fromkeys(SUPPORT_SELECTORS, (0, 4)),
    **dict.fromkeys(_SPEEDS, (1, 400)),
    **dict.fromkeys(_ACCELERATIONS, (100, 20000)),
    **dict.fromkeys(_FANS, (0, 100)),
    "close_fan_the_first_x_layers": (0, 50),
    "support_interface_top_layers": (0, 10),
    "support_interface_bottom_layers": (0, 10),
    "ironing_flow": (1, 100),
    "ironing_speed": (1, 200),
}
_LENGTHS = {
    "initial_layer_print_height": (0.08, 0.4),
    "top_shell_thickness": (0, 10),
    "bottom_shell_thickness": (0, 10),
    "support_top_z_distance": (0, 2),
    "support_bottom_z_distance": (0, 2),
    "support_object_xy_distance": (0, 5),
    "ironing_spacing": (0.05, 1),
}
_PATTERNS = ("monotonicline", "monotonic", "rectilinear", "concentric")
_CHOICES = {
    "top_surface_pattern": _PATTERNS,
    "bottom_surface_pattern": _PATTERNS,
    "ironing_type": ("no ironing", "top", "topmost", "solid"),
}
_FLAGS = {"support_on_build_plate_only"}
_KEYS = sorted(_INTEGERS.keys() | _LENGTHS.keys() | _CHOICES.keys() | _FLAGS)
_VECTORS = _FANS | _ACCELERATIONS | _SPEEDS


@dataclass(frozen=True)
class _Limits:
    first_min: float
    first_max: float
    acceleration: int | None


def _acceleration_limit(machine: dict) -> int | None:
    maximum = 20000
    for axis in ("extruding", "x", "y"):
        vector = machine.get("machine_max_acceleration_" + axis)
        if (
            not isinstance(vector, list)
            or not vector
            or not re.fullmatch(r"[0-9]{1,6}", vector[0])
        ):
            return None
        maximum = min(maximum, int(vector[0]))
    return maximum if maximum >= 100 else None


def _limits(machine: dict) -> _Limits:
    lower, upper = _LENGTHS["initial_layer_print_height"]
    return _Limits(
        max(lower, math.ceil(float(machine["min_layer_height"][0]) * 100 - 1e-8) / 100),
        min(
            upper, math.floor(float(machine["max_layer_height"][0]) * 100 + 1e-8) / 100
        ),
        _acceleration_limit(machine),
    )


def _allowed(key: str, value: Value, limits: _Limits) -> bool:
    if key in _CHOICES:
        return isinstance(value, str) and value in _CHOICES[key]
    if key in _FLAGS:
        return type(value) is bool
    if key in _INTEGERS:
        minimum, maximum = _INTEGERS[key]
        if type(value) is not int:
            return False
        if key in _ACCELERATIONS:
            if limits.acceleration is None:
                return False
            if key == "inner_wall_acceleration" and value == 0:
                return True
            maximum = limits.acceleration
        return minimum <= value <= maximum
    if key in _LENGTHS:
        minimum, maximum = _LENGTHS[key]
        if key == "initial_layer_print_height":
            minimum, maximum = limits.first_min, limits.first_max
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and minimum <= value <= maximum
            and round(value, 2) == value
        )
    return False


def _native(key: str, raw: object) -> Value | None:
    if key in _VECTORS:
        if (
            not isinstance(raw, list)
            or not 1 <= len(raw) <= 16
            or any(v != raw[0] for v in raw)
        ):
            return None
        raw = raw[0]
    if not isinstance(raw, str):
        return None
    if key in _FLAGS:
        return raw == "1" if raw in ("0", "1") else None
    if key in _CHOICES:
        return raw
    if key == "ironing_flow":
        if not raw.endswith("%"):
            return None
        raw = raw[:-1]
    if not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6})?", raw):
        return None
    number = float(raw)
    return int(number) if key in _INTEGERS and number.is_integer() else number


def _defaults(
    limits: _Limits, process: dict, filament: dict, *, multicolor: bool
) -> dict[str, Value]:
    defaults = {}
    can_assign = multicolor and all(process.get(k) == "0" for k in SUPPORT_SELECTORS)
    for key in _KEYS:
        if key in SUPPORT_SELECTORS and not can_assign:
            continue
        native = filament if key in _FANS else process
        value = _native(key, native.get(key))
        if value is not None and _allowed(key, value, limits):
            defaults[key] = value
    if not _fan_order(defaults):
        defaults.pop("fan_min_speed", None)
        defaults.pop("fan_max_speed", None)
    return defaults


def _fan_order(values: dict[str, Value]) -> bool:
    low = values.get("fan_min_speed")
    high = values.get("fan_max_speed")
    return type(low) is int and type(high) is int and low <= high


def describe_expert(
    machine: dict, process: dict, filament: dict, *, multicolor: bool
) -> dict:
    limits = _limits(machine)
    defaults = _defaults(limits, process, filament, multicolor=multicolor)
    result: dict = {"expert_defaults": defaults} if defaults else {}
    if "initial_layer_print_height" in defaults:
        result["initial_layer_height_range_mm"] = [limits.first_min, limits.first_max]
    if _ACCELERATIONS.intersection(defaults):
        result["max_acceleration_mm_s2"] = limits.acceleration
    return result


def _render(key: str, value: Value) -> str:
    if key in _FLAGS:
        return "1" if value else "0"
    if key == "ironing_flow":
        return f"{value}%"
    if key in _LENGTHS:
        return f"{float(value):.2f}".rstrip("0").rstrip(".")
    return str(value)


def apply_expert(
    machine: dict, process: dict, filament: dict, edits: dict, *, support_slots: int
) -> tuple[dict, dict]:
    if not isinstance(edits, dict) or len(edits) > len(_KEYS):
        raise ValueError("Expected expert settings")
    if not edits:
        return process, filament
    limits = _limits(machine)
    defaults = _defaults(limits, process, filament, multicolor=bool(support_slots))
    if edits.keys() - defaults.keys() or not all(
        _allowed(k, v, limits) for k, v in edits.items()
    ):
        raise ValueError("Unsupported expert setting or value")
    if ("fan_min_speed" in edits or "fan_max_speed" in edits) and not _fan_order(
        defaults | edits
    ):
        raise ValueError("The minimum fan speed exceeds the maximum")
    for key in SUPPORT_SELECTORS:
        slot = edits.get(key, 0)
        if slot and (process["enable_support"] != "1" or slot > support_slots):
            raise ValueError("Enable supports and select a filament on this plate")
    process, filament = process.copy(), filament.copy()
    for key, value in edits.items():
        native = filament if key in _FANS else process
        rendered = _render(key, value)
        native[key] = [rendered] * len(native[key]) if key in _VECTORS else rendered
    return process, filament


def verify_expert(
    effective: dict, process: dict, filament: dict, keys: frozenset[str], slots: int
) -> None:
    for key in keys:
        native = (filament if key in _FANS else process)[key]
        raw = effective.get(key)
        if _native(key, raw) != _native(key, native):
            raise ValueError("The effective expert settings differ from the request")
        if key in _VECTORS:
            size = len(native)
            if key in _FANS:
                size = slots * (
                    len(filament["nozzle_temperature"])
                    if key in ("fan_min_speed", "fan_max_speed")
                    else 1
                )
            if not isinstance(raw, list) or len(raw) != size:
                raise ValueError("Incomplete expert settings vector")
