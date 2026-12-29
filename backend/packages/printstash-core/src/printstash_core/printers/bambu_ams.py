"""Read the condition of every AMS and name its trays as the printer does."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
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
    AMS_LITE_A2 = "ams_lite_a2"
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
        5: AmsModel.AMS_LITE_A2,
        6: AmsModel.AMS_3H,
        7: AmsModel.AMS_3P,
    }
)
_MODEL_NAMES: Mapping[AmsModel, str] = MappingProxyType(
    {
        AmsModel.AMS: "AMS",
        AmsModel.AMS_LITE: "AMS lite",
        AmsModel.AMS_LITE_A2: "AMS lite",
        AmsModel.AMS_2_PRO: "AMS 2 Pro",
        AmsModel.AMS_HT: "AMS HT",
        AmsModel.AMS_3H: "AMS 3H",
        AmsModel.AMS_3P: "AMS 3P",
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


def _letter(unit_id: str) -> str | None:
    """A to D for the four usual units, HT-A onwards for the single-spool ones."""
    number = telemetry_counter(unit_id)
    if number is None:
        return None
    if number < len(_LETTERS):
        return _LETTERS[number]
    if 0 <= number - _FIRST_SINGLE < len(_LETTERS):
        return f"HT-{_LETTERS[number - _FIRST_SINGLE]}"
    return None


def unit_name(unit_id: str, model: AmsModel | None) -> str:
    """The letter the printer gives a unit, else its model, else its number."""
    return _letter(unit_id) or (_MODEL_NAMES[model] if model else unit_id)


def _unit_names(units: Iterable[AmsUnit]) -> dict[str, str]:
    """Name every connected unit. Two that share a name are numbered apart."""
    named: dict[str, list[str]] = {}
    for unit in units:
        named.setdefault(unit_name(unit.unit, unit.model), []).append(unit.unit)
    names: dict[str, str] = {}
    for name, sharing in named.items():
        for index, unit_id in enumerate(sorted(sharing, key=_order), start=1):
            names[unit_id] = name if len(sharing) == 1 else f"{name} {index}"
    return names


def _order(unit_id: str) -> tuple[int, str]:
    return telemetry_counter(unit_id) or 0, unit_id


def _within(value: object, low: int, high: int) -> int | None:
    number = telemetry_counter(value)
    return number if number is not None and low <= number <= high else None


def _read(unit_id: str, unit: Mapping[str, object], known: AmsUnit | None) -> AmsUnit:
    current = known or AmsUnit(unit_id, unit_id)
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
        connected = read if complete else {**self._units, **read}
        names = _unit_names(connected.values())
        self._units = {
            unit_id: replace(unit, name=names[unit_id])
            for unit_id, unit in connected.items()
        }
        return {"material_units": {"units": [asdict(u) for u in self._units.values()]}}

    def tray_name(self, unit_id: str, tray_id: str) -> str:
        """A1 to D4, or the name of the unit and the place of the tray in it."""
        known = self._units.get(unit_id)
        name = known.name if known else unit_name(unit_id, None)
        letter, position = _letter(unit_id), telemetry_counter(tray_id)
        if letter and letter.startswith("HT-"):
            return name
        if position is None or name == unit_id:
            return f"{name}-{tray_id}"
        return f"{name}{position + 1}" if letter else f"{name}-{position + 1}"
