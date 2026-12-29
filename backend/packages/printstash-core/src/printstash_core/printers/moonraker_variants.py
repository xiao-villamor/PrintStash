"""What a Moonraker preset changes: its readings and how its answers are read."""

from __future__ import annotations

from collections.abc import Mapping
from math import isfinite
from typing import Any, TypedDict

from .models import CHAMBER_HEATER, CHAMBER_SENSOR

_U1_TOOLS = ("extruder", "extruder1", "extruder2", "extruder3")
_CAVITY = "temperature_sensor cavity"
_FAN = "fan_generic fan0"
_K2_CHAMBER = "temperature_sensor chamber_temp"
_K2_FAN = "output_pin fan0"
_SOVOL_CHAMBERS = {
    "sovol_sv08": "heater_generic chamber_temp",
    "sovol_zero": "heater_generic chamber_heater",
}


def has_spoolman(variant: str | None) -> bool:
    """Whether the printer's Moonraker can name an active Spoolman spool."""
    return variant != "creality_k2"


def start_may_have_begun(variant: str | None, status_code: int | None) -> bool:
    """Whether this refusal of a start still leaves a print possible.

    Rinkhals passes the start on to the printer's own firmware and answers 400
    when that stays silent, so its 400 does not say that nothing started.
    """
    return variant == "anycubic_rinkhals" and status_code == 400


class _Nozzle(TypedDict):
    temperature: int | float | None
    target: int | float | None
    can_extrude: bool | None


_EMPTY_TOOL: _Nozzle = {"temperature": None, "target": None, "can_extrude": None}


def _number(value: object) -> int | float | None:
    if type(value) is int or (isinstance(value, float) and isfinite(value)):
        return value
    return None


def _update_nozzle(reading: _Nozzle, delta: object) -> None:
    if not isinstance(delta, Mapping):
        reading.update(_EMPTY_TOOL)
        return
    if "temperature" in delta:
        reading["temperature"] = _number(delta["temperature"])
    if "target" in delta:
        reading["target"] = _number(delta["target"])
    if "can_extrude" in delta:
        ready = delta["can_extrude"]
        reading["can_extrude"] = ready if isinstance(ready, bool) else None


class _ReadingAlias:
    def __init__(
        self,
        native: str,
        field: str,
        canonical: str,
        *other: str,
        native_field: str | None = None,
    ) -> None:
        self.native = native
        self.native_field = native_field or field
        self.field = field
        self._canonical = canonical
        self._standard = (canonical, *other)
        self._values: dict[str, int | float | None] = {}

    def _projected(self) -> int | float | None:
        if any(self._values.get(key) is not None for key in self._standard):
            return self._values.get(self._canonical)
        return self._values.get(self.native)

    def apply(self, status: dict[str, Any]) -> None:
        previous = self._projected()
        for key in (*self._standard, self.native):
            if key not in status:
                continue
            native = key == self.native
            delta = status.pop(key) if native else status[key]
            source = self.native_field if native else self.field
            if isinstance(delta, Mapping) and source not in delta:
                continue
            fields = delta if isinstance(delta, Mapping) else {}
            value = _number(fields.get(source))
            if self.field == "speed" and value is not None and not 0 <= value <= 1:
                value = None
            self._values[key] = value
            if not native:
                status[key] = {**fields, self.field: value}
        projected = self._projected()
        current = status.get(self._canonical, {})
        if previous != projected or self.field in current:
            status[self._canonical] = {**current, self.field: projected}


class VariantStatus:
    def __init__(self, variant: str | None) -> None:
        self._selected: str | None = None
        self._aliases: list[_ReadingAlias] = []
        self._tools: dict[str, _Nozzle] = {}
        if variant == "snapmaker_u1":
            self._tools = {name: _EMPTY_TOOL.copy() for name in _U1_TOOLS}
            self._aliases.append(
                _ReadingAlias(_CAVITY, "temperature", CHAMBER_SENSOR, CHAMBER_HEATER)
            )
        elif variant == "creality_k2":
            self._aliases.append(
                _ReadingAlias(
                    _K2_CHAMBER, "temperature", CHAMBER_SENSOR, CHAMBER_HEATER
                )
            )
            self._aliases.append(
                _ReadingAlias(_K2_FAN, "speed", "fan", native_field="value")
            )
        elif variant is not None and variant in _SOVOL_CHAMBERS:
            self._aliases.append(
                _ReadingAlias(
                    _SOVOL_CHAMBERS[variant],
                    "temperature",
                    CHAMBER_HEATER,
                    CHAMBER_SENSOR,
                )
            )
            self._aliases.append(_ReadingAlias(_FAN, "speed", "fan"))

    def objects(
        self, standard: dict[str, list[str] | None]
    ) -> dict[str, list[str] | None]:
        if not self._aliases:
            return standard
        objects = standard.copy()
        for alias in self._aliases:
            objects[alias.native] = [alias.native_field]
        if self._tools:
            for name in _U1_TOOLS[1:]:
                objects[name] = standard["extruder"]
        return objects

    def normalize(self, status: dict[str, Any]) -> dict[str, Any]:
        if self._tools:
            self._nozzles(status)
        for alias in self._aliases:
            alias.apply(status)
        return status

    def _nozzles(self, status: dict[str, Any]) -> None:
        toolhead = status.get("toolhead", {})
        if not isinstance(toolhead, Mapping):
            toolhead = status["toolhead"] = {"extruder": None}
        refresh = "extruder" in toolhead
        if refresh:
            selected = toolhead["extruder"]
            self._selected = selected if selected in _U1_TOOLS else None
        for index, name in enumerate(_U1_TOOLS):
            if name not in status:
                continue
            reading = self._tools[name]
            _update_nozzle(reading, status.pop(name))
            status[f"temperature_sensor nozzle T{index}"] = reading.copy()
            refresh |= name == self._selected
        if refresh:
            active = self._tools[self._selected] if self._selected else _EMPTY_TOOL
            status["extruder"] = active.copy()
