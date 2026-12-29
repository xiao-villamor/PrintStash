"""Read each nozzle of a Bambu printer that has several.

The readings use the shape of every other printer with several tools: one
``temperature_sensor nozzle T{index}`` section for each, and the one in use as
``toolhead.extruder``. A printer with one nozzle says nothing here.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType

from .models import telemetry_counter

_HOTTEST = 500
_LOW_WORD = 0xFFFF
_COUNT_BITS = 0xF
_REPORTED_STATE = 0xFFF


class NozzleSide(StrEnum):
    """Where a nozzle is, seen from the front of the printer."""

    LEFT = "left"
    RIGHT = "right"


_SIDES = MappingProxyType({0: NozzleSide.RIGHT, 1: NozzleSide.LEFT})
_PAIR = len(_SIDES)


def packed_degrees(value: object) -> int | None:
    """A number that carries a reading with its target above it, or None."""
    packed = telemetry_counter(value)
    if packed is None or max(packed & _LOW_WORD, packed >> 16) > _HOTTEST:
        return None
    return packed


def nozzle_state(value: object) -> int | None:
    """The bits that count the nozzles and name the one in use and the next one."""
    state = telemetry_counter(value)
    return None if state is None else state & _REPORTED_STATE


def _entries(info: object) -> dict[int, Mapping[str, object]]:
    found: dict[int, Mapping[str, object]] = {}
    for item in info if isinstance(info, list) else ():
        index = telemetry_counter(item.get("id")) if isinstance(item, dict) else None
        if index is not None:
            found[index] = item
    return found


class NozzleReader:
    """Follow the nozzles of one printer, whose reports arrive in pieces."""

    def __init__(self) -> None:
        self._count = 0

    def follow(
        self, report: Mapping[str, object], *, complete: bool
    ) -> dict[str, object]:
        """The sections this report settles, or nothing for a single nozzle."""
        device = report.get("device")
        extruder = device.get("extruder") if isinstance(device, dict) else None
        if not isinstance(extruder, dict):
            return self._all_unknown() if complete and self._count >= _PAIR else {}
        entries = _entries(extruder.get("info"))
        state = nozzle_state(extruder.get("state"))
        if state is not None:
            self._count = state & _COUNT_BITS
        elif complete:
            self._count = len(entries)
        if self._count < _PAIR:
            return {}
        status: dict[str, object] = {
            f"temperature_sensor nozzle T{index}": self._reading(index, entries)
            for index in range(self._count)
            if complete or "temp" in entries.get(index, {})
        }
        if state is not None or complete:
            status["toolhead"] = {"extruder": self._active(state)}
        return status

    def _all_unknown(self) -> dict[str, object]:
        return {
            **{
                f"temperature_sensor nozzle T{index}": self._reading(index, {})
                for index in range(self._count)
            },
            "toolhead": {"extruder": None},
        }

    def _reading(
        self, index: int, entries: Mapping[int, Mapping[str, object]]
    ) -> dict[str, object]:
        packed = packed_degrees(entries.get(index, {}).get("temp"))
        side = _SIDES[index].value if self._count == _PAIR else None
        return {
            "side": side,
            "temperature": None if packed is None else packed & _LOW_WORD,
            "target": None if packed is None else packed >> 16,
        }

    def _active(self, state: int | None) -> str | None:
        index = None if state is None else state >> 4 & _COUNT_BITS
        if index is None or index >= self._count:
            return None
        return "extruder" if index == 0 else f"extruder{index}"
