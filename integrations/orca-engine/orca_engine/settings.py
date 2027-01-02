"""Translate the plate editor’s supported values to and from native Orca presets."""

import re
from typing import TypeAlias

Value: TypeAlias = str | int | float | bool
LAYER_HEIGHTS_MM = (0.12, 0.16, 0.2, 0.24, 0.28)
_SPEEDS = {
    "initial_layer_speed",
    "outer_wall_speed",
    "inner_wall_speed",
    "sparse_infill_speed",
}
_INTEGERS = {
    "wall_loops": (1, 8),
    "top_shell_layers": (0, 20),
    "bottom_shell_layers": (0, 20),
    "sparse_infill_density": (0, 80),
    "support_threshold_angle": (0, 90),
    "skirt_loops": (0, 20),
    **dict.fromkeys(_SPEEDS, (1, 400)),
}
_CHOICES = {
    "seam_position": ("aligned", "nearest", "random", "back"),
    "wall_generator": ("classic", "arachne"),
    "sparse_infill_pattern": (
        "crosshatch",
        "grid",
        "gyroid",
        "rectilinear",
        "honeycomb",
    ),
    "support_type": ("tree(auto)", "normal(auto)"),
    "brim_type": ("auto_brim", "no_brim", "outer_only", "inner_only"),
}
_FLAGS = {"enable_support", "enable_arc_fitting"}
_KEYS = sorted(
    _INTEGERS.keys() | _CHOICES.keys() | _FLAGS | {"layer_height", "brim_width"}
)


def _check(key: str, value: object) -> None:
    if key in _INTEGERS:
        low, high = _INTEGERS[key]
        valid = type(value) is int and low <= value <= high
    elif key in _CHOICES:
        valid = isinstance(value, str) and value in _CHOICES[key]
    elif key in _FLAGS:
        valid = isinstance(value, bool)
    elif key == "layer_height":
        valid = type(value) is float and value in LAYER_HEIGHTS_MM
    elif key == "brim_width":
        valid = (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and 0 <= value <= 30
        )
    else:
        raise ValueError("Only supported print settings may be changed")
    if not valid:
        raise ValueError(f"Check the value of {key}")


def _decode(key: str, value: object) -> Value:
    if not isinstance(value, str) or not value:
        raise ValueError(f"Invalid native {key}")
    if key in _FLAGS:
        if value in ("0", "1"):
            return value == "1"
        if key == "enable_arc_fitting" and value in ("enabled", "disabled"):
            return value == "enabled"
        raise ValueError(f"Invalid native {key}")
    if key in _CHOICES:
        return value
    if key == "sparse_infill_density":
        if not value.endswith("%"):
            raise ValueError(f"Invalid native {key}")
        value = value[:-1]
    pattern = (
        r"[0-9]{1,6}(?:\.[0-9]{1,24})?(?:e[+-]?[0-9]{1,3})?"
        if key == "brim_width"
        else r"[0-9]{1,6}(?:\.[0-9]{1,9})?"
    )
    if not re.fullmatch(pattern, value):
        raise ValueError(f"Invalid native {key}")
    number = float(value)
    if key in _INTEGERS and number.is_integer():
        return int(number)
    return number


def read_settings(process: dict) -> dict[str, Value]:
    defaults = {}
    for key in _KEYS:
        raw = process.get(key)
        if key in _SPEEDS and isinstance(raw, list):
            if not raw:
                raise ValueError(f"Missing native {key}")
            raw = raw[0]
        value = _decode(key, raw)
        _check(key, value)
        defaults[key] = value
    return defaults


def apply_settings(process: dict, edits: dict) -> dict:
    if not isinstance(edits, dict) or len(edits) > len(_KEYS):
        raise ValueError("Expected an object with print settings")
    defaults = read_settings(process)
    result = process.copy()
    for key, value in edits.items():
        _check(key, value)
        if value == defaults[key]:
            continue
        if key in _FLAGS:
            rendered = "1" if value else "0"
        elif key == "sparse_infill_density":
            rendered = f"{value}%"
        elif key == "brim_width" and value == 0:
            rendered = "0"
        else:
            rendered = str(value)
        original = process[key]
        result[key] = (
            [rendered] * len(original) if isinstance(original, list) else rendered
        )
    return result
