"""Read the material station of a Flashforge printer from its ``/detail`` answer.

Flashforge's slicer source names the fields. A person or the slicer enters a
slot's material and color. ``hasFilament`` says whether the slot holds filament,
without saying what makes the printer think so.

A printer that can have a station and does not describe it is unread. Slots its
count promises and its list leaves out are unknown, never empty.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .material_stations import (
    STATION_STATUS_KEY,
    MaterialStation,
    NoStation,
    StationReport,
    StationSlots,
    StationUnread,
)
from .models import telemetry_counter
from .station_slots import (
    MAX_STATION_SLOTS,
    PresenceBasis,
    Slot,
    StationUnreadable,
    reported_color,
    reported_name,
)

STATION_FEED_KEY = "material_feed"

_STATION_MODELS = (38, "0026", 40, "0028", "28", 41, "0029", "29")
_STATES = {True: "loaded", False: "empty", None: "unknown"}


def _flag(value: object) -> bool | None:
    """Firmware sends ``true`` or ``1``. Anything else says nothing."""
    return bool(value) if isinstance(value, int) and value in (0, 1) else None


def _descriptions(infos: object) -> dict[int, Mapping[str, Any]]:
    if not isinstance(infos, list):
        raise StationUnreadable("flashforge_slots")
    described: dict[int, Mapping[str, Any]] = {}
    for info in infos:
        number = info.get("slotId") if isinstance(info, Mapping) else None
        if (
            type(number) is not int
            or not 1 <= number <= MAX_STATION_SLOTS
            or number in described
        ):
            raise StationUnreadable("flashforge_slot")
        described[number] = info
    return described


def _slot_key(number: int) -> str:
    return f"{MaterialStation.FLASHFORGE_STATION.value}:0:{number}"


def _slot(number: int, info: Mapping[str, Any]) -> Slot:
    filament = _flag(info.get("hasFilament"))
    slot: Slot = {
        "slot_key": _slot_key(number),
        "label": f"Slot {number}",
        "state": _STATES[filament],
        "presence_basis": PresenceBasis.UNKNOWN.value,
    }
    if filament is not False:
        material = reported_name(info.get("materialName"))
        slot["material_type"] = None if material == "?" else material
        slot["color_hex"] = reported_color(info.get("materialColor"))
    return slot


def _station(detail: Mapping[str, object]) -> StationReport:
    connected = _flag(detail.get("hasMatlStation"))
    if connected is False:
        return NoStation()
    station = detail.get("matlStationInfo")
    if station is None:
        expected = (
            connected
            or detail.get("pid") in _STATION_MODELS
            or detail.get("nozzleCnt") == 4
        )
        return StationUnread() if expected else NoStation()
    if not isinstance(station, Mapping):
        return StationUnread()
    count = telemetry_counter(station.get("slotCnt"))
    try:
        described = _descriptions(station.get("slotInfos"))
    except StationUnreadable:
        return StationUnread()
    last = max([count or 0, *described])
    if last == 0:
        return NoStation() if count == 0 and not connected else StationUnread()
    if last > MAX_STATION_SLOTS:
        return StationUnread()
    return StationSlots(
        MaterialStation.FLASHFORGE_STATION,
        tuple(
            _slot(number, described.get(number, {})) for number in range(1, last + 1)
        ),
    )


def _slot_in_use(detail: Mapping[str, object], report: StationReport) -> str | None:
    """The slot the printer names as current. It names 0 for none."""
    station = detail.get("matlStationInfo")
    if not isinstance(report, StationSlots) or not isinstance(station, Mapping):
        return None
    current = telemetry_counter(station.get("currentSlot"))
    if not current or current > len(report.slots):
        return None
    return _slot_key(current)


def flashforge_station_status(detail: Mapping[str, object]) -> dict[str, Any]:
    """The station's slots for the material state, and its feed for the live status."""
    report = _station(detail)
    return {
        STATION_STATUS_KEY: report,
        STATION_FEED_KEY: {"slot_key": _slot_in_use(detail, report)},
    }
