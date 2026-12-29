"""Read the condition of every AMS and name its trays as the printer does."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from types import MappingProxyType

from .bambu_feeds import ams_units, hex_bits
from .models import telemetry_counter, telemetry_number

_FIRST_SINGLE = 128
_LETTERS = "ABCDEFGH"


class AmsModel(StrEnum):
    AMS = "ams"
    AMS_LITE = "ams_lite"
    AMS_2_PRO = "ams_2_pro"
    AMS_HT = "ams_ht"
    AMS_3H = "ams_3h"
    AMS_3P = "ams_3p"


_MODELS = MappingProxyType(
    {
        1: AmsModel.AMS,
        2: AmsModel.AMS_LITE,
        3: AmsModel.AMS_2_PRO,
        4: AmsModel.AMS_HT,
        6: AmsModel.AMS_3H,
        7: AmsModel.AMS_3P,
    }
)


@dataclass(frozen=True)
class AmsUnit:
    """``dryness`` is the printer's own scale, from 1 (humid) to 5 (dry)."""

    unit: str
    name: str
    model: AmsModel | None = None
    humidity_percent: int | None = None
    dryness: int | None = None
    temperature: float | None = None
    drying_minutes: int | None = None


def unit_name(unit_id: str) -> str:
    """A to D for the four usual units, HT-A onwards for the single-spool ones."""
    number = telemetry_counter(unit_id)
    if number is None:
        return unit_id
    if number < len(_LETTERS):
        return _LETTERS[number]
    if 0 <= number - _FIRST_SINGLE < len(_LETTERS):
        return f"HT-{_LETTERS[number - _FIRST_SINGLE]}"
    return unit_id


def tray_name(unit_id: str, tray_id: str) -> str:
    name = unit_name(unit_id)
    if name.startswith("HT-"):
        return name
    position = telemetry_counter(tray_id)
    if position is None or name not in _LETTERS:
        return f"{name}-{tray_id}"
    return f"{name}{position + 1}"


def _within(value: object, low: int, high: int) -> int | None:
    number = telemetry_counter(value)
    return number if number is not None and low <= number <= high else None


def _read(unit_id: str, unit: Mapping[str, object], known: AmsUnit | None) -> AmsUnit:
    current = known or AmsUnit(unit_id, unit_name(unit_id))
    info = hex_bits(unit.get("info"))
    temperature = telemetry_number(unit.get("temp"))
    readings = {
        "model": None if info is None else _MODELS.get(info & 0xF),
        "humidity_percent": _within(unit.get("humidity_raw"), 1, 100),
        "dryness": _within(unit.get("humidity"), 1, 5),
        "temperature": temperature
        if temperature is not None and 0 < temperature <= 100
        else None,
        "drying_minutes": _within(unit.get("dry_time"), 0, 60 * 48),
    }
    return replace(
        current,
        **{name: value for name, value in readings.items() if value is not None},
    )


class AmsReader:
    """Keep the last condition of each AMS while it stays connected."""

    def __init__(self) -> None:
        self._units: dict[str, AmsUnit] = {}

    def follow(
        self, report: Mapping[str, object], *, complete: bool
    ) -> dict[str, object]:
        """The ``material_units`` section this report settles, or nothing."""
        units = ams_units(dict(report))
        if units is None:
            return {}
        read = {
            unit_id: _read(unit_id, unit, self._units.get(unit_id))
            for unit_id, unit in units.items()
        }
        self._units = read if complete else {**self._units, **read}
        return {"material_units": {"units": [asdict(u) for u in self._units.values()]}}
