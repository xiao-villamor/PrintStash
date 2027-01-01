"""Project text and presets are hints. Only independently validated values survive."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping

from pydantic import TypeAdapter

from app.modules.slicing.imports import (
    EXPERT_TYPES,
    SETTING_TYPES,
    ImportFilament,
    ImportWarning,
    Refusal,
    Scalar,
    Settings,
)
from app.schemas.slicing import (
    LAYER_HEIGHTS,
    MAX_FILAMENTS,
    SliceOverrides,
)
from app.schemas.slicing_expert import ExpertSettings

_PROJECT_HINTS = {
    "printer_model",
    "print_settings_id",
    "nozzle_diameter",
    "printable_area",
    "filament_type",
    "filament_colour",
    "filament_settings_id",
}


def label(value: object, warnings: set[ImportWarning]) -> str | None:
    if value is None or value == "":
        return None
    if (
        not isinstance(value, str)
        or len(value) > 256
        or any(unicodedata.category(char).startswith("C") for char in value)
    ):
        warnings.add(ImportWarning.METADATA)
        return None
    name = value.strip().replace("\\", "/").rsplit("/", 1)[-1]
    if name != value:
        warnings.add(ImportWarning.METADATA)
    return name or None


_TYPES = {
    key: adapter.json_schema().get("type")
    for key, adapter in (SETTING_TYPES | EXPERT_TYPES).items()
}
_EXPERT = TypeAdapter(ExpertSettings)


def _scalar(key: str, raw: object) -> Scalar:
    if isinstance(raw, list) and len(raw) == 1:
        raw = raw[0]
    if isinstance(raw, str):
        kind = _TYPES[key]
        if kind == "boolean":
            if raw.lower() not in ("0", "1", "true", "false"):
                raise ValueError("Invalid switch")
            raw = raw.lower() in ("1", "true")
        elif kind == "integer" or key == "inner_wall_acceleration":
            value = (
                raw.removesuffix("%")
                if key in ("sparse_infill_density", "ironing_flow")
                else raw
            )
            if not value.isascii() or not value.isdigit() or len(value) > 8:
                raise ValueError("Invalid integer")
            raw = int(value)
        elif kind == "number":
            raw = float(raw)
    adapter = SETTING_TYPES[key] if key in SETTING_TYPES else EXPERT_TYPES[key]
    value = adapter.validate_python(raw)
    if key == "layer_height" and value not in LAYER_HEIGHTS:
        raise ValueError("Unsupported layer height")
    if not isinstance(value, (int, float, str)):
        raise ValueError("Unsupported project value")
    return value


def settings(
    raw: Mapping[str, object],
    warnings: set[ImportWarning],
    *,
    overrides: bool = False,
) -> Settings:
    result: Settings = {}
    expert: dict[str, Scalar] = {}
    for key in sorted(raw):
        if key not in SETTING_TYPES and key not in EXPERT_TYPES:
            if key not in _PROJECT_HINTS:
                warnings.add(ImportWarning.SETTINGS)
            continue
        if overrides and key not in SliceOverrides.__annotations__:
            warnings.add(ImportWarning.SETTINGS)
            continue
        try:
            if key in EXPERT_TYPES:
                expert[key] = _scalar(key, raw[key])
            else:
                result[key] = _scalar(key, raw[key])
        except ValueError, OverflowError:
            warnings.add(ImportWarning.SETTINGS)
    if expert:
        result["expert"] = _EXPERT.validate_python(expert)
    return result


def nozzle(raw: object, warnings: set[ImportWarning]) -> float | None:
    if raw is None:
        return None
    values = raw if isinstance(raw, list) else [raw]
    if (
        len(values) == 1
        and isinstance(values[0], (str, int, float))
        and not isinstance(values[0], bool)
    ):
        try:
            diameter = float(values[0])
        except ValueError, OverflowError:
            pass
        else:
            if math.isfinite(diameter) and 0 < diameter <= 10:
                return diameter
    warnings.add(ImportWarning.SETTINGS)
    return None


def color(value: object, warnings: set[ImportWarning]) -> str | None:
    if isinstance(value, str) and re.fullmatch(
        r"#[a-fA-F0-9]{6}(?:[a-fA-F0-9]{2})?", value
    ):
        if value[7:].upper() not in ("", "FF"):
            warnings.add(ImportWarning.MATERIALS)
        return value[:7].upper()
    warnings.add(ImportWarning.MATERIALS)
    return None


def filaments(
    raw: Mapping[str, object], warnings: set[ImportWarning]
) -> list[ImportFilament]:
    def values(key: str) -> list:
        value = raw.get(key, [])
        return value if isinstance(value, list) else [value]

    materials = values("filament_type")
    colors = values("filament_colour")
    names = values("filament_settings_id")
    count = max(len(materials), len(colors), len(names))
    if count > MAX_FILAMENTS:
        raise Refusal.UNSUPPORTED.error()
    if any(len(row) not in (0, count) for row in (materials, colors, names)):
        warnings.add(ImportWarning.MATERIALS)
    return [
        ImportFilament(
            slot=index + 1,
            material=label(materials[index], warnings)
            if index < len(materials)
            else None,
            color=color(colors[index], warnings) if index < len(colors) else None,
            name=label(names[index], warnings) if index < len(names) else None,
        )
        for index in range(count)
    ]
