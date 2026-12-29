"""Read the lanes other software writes to Moonraker's ``lane_data`` namespace.

AFC, Happy Hare and several community firmwares publish there what they were told
about each lane. The list survives a stopped Klipper and proves no spool, so every
lane has an unknown state. Moonraker does not announce a change, so ``LanePace``
decides when the list is worth another request.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from .station_slots import (
    MAX_NUMBER_DIGITS,
    MAX_STATION_SLOTS,
    PresenceBasis,
    Slot,
    StationUnreadable,
    reported_color,
    reported_name,
    reported_spool,
)

LANE_NAMESPACE = "lane_data"
LANE_CHANGER = "AFC"
LANE_OBJECT_PREFIX = "AFC_lane "
LANE_OBJECT_FIELDS = ["map", "material", "color", "spool_id"]

_SETTLE_S = 2.0
_INTERVAL_S = 60.0
_LONGEST_INTERVAL_S = 3600.0
_ACTIVE = frozenset({"printing", "paused"})
_NUMBER = re.compile(rf"[0-9]{{1,{MAX_NUMBER_DIGITS}}}")
_NUMBERED_KEY = re.compile(rf"(?:T|lane)({_NUMBER.pattern})")


class LaneReading(StrEnum):
    """What one request for the lanes brought back."""

    WRITTEN = "written"
    ABSENT = "absent"
    UNREAD = "unread"


def _lane_number(key: str, record: Mapping[str, Any]) -> int:
    lane = record.get("lane")
    if lane is None:
        match = _NUMBERED_KEY.fullmatch(key)
        lane = match[1] if match else None
    if type(lane) is int and 0 <= lane < 10**MAX_NUMBER_DIGITS:
        return lane
    if isinstance(lane, str) and _NUMBER.fullmatch(lane):
        return int(lane)
    raise StationUnreadable("a lane has no number")


def lane_material_slots(written: object) -> list[Slot]:
    """One slot per lane, or ``StationUnreadable`` when two writers disagree.

    AFC repeats a lane under each virtual tool it feeds. Only the spool number
    tells such copies apart from two alike spools.
    """
    if not isinstance(written, Mapping) or len(written) > MAX_STATION_SLOTS:
        raise StationUnreadable("lane_data is not a list of lanes")
    lanes: dict[int, Slot] = {}
    for key, record in written.items():
        if not isinstance(record, Mapping):
            raise StationUnreadable("a lane is not a record")
        number = _lane_number(str(key), record)
        slot: Slot = {
            "slot_key": f"moonraker_lanes:0:{number}",
            "label": f"Lane {number}",
            "state": "unknown",
            "presence_basis": PresenceBasis.UNKNOWN,
            "material_type": reported_name(record.get("material")),
            "material_brand": reported_name(record.get("vendor_name")),
            "color_hex": reported_color(record.get("color")),
            "external_spool_id": reported_spool(record.get("spool_id")),
        }
        if lanes.setdefault(number, slot) != slot:
            raise StationUnreadable("two writers disagree about a lane")
    slots: list[Slot] = []
    spools: set[int] = set()
    for number in sorted(lanes):
        spool = lanes[number]["external_spool_id"]
        if spool in spools:
            continue
        if spool is not None:
            spools.add(spool)
        slots.append(lanes[number])
    return slots


class LanePace:
    """When to read ``lane_data`` again; times are seconds of one steady clock.

    A change is read once it settles. A print allows one reading a minute, whatever
    changes, and so does a list that could not be understood. While nobody has
    written lanes, each reading of a print doubles the wait for the next one.
    """

    def __init__(self) -> None:
        self._lanes: dict[str, dict[str, Any]] = {}
        self._active = False
        self._reading = LaneReading.ABSENT
        self._interval = _INTERVAL_S
        self._changed_at: float | None = None
        self._read_at = 0.0

    def observe(self, frame: Mapping[str, Any], now: float) -> None:
        print_stats = frame.get("print_stats")
        if isinstance(print_stats, Mapping) and "state" in print_stats:
            active = print_stats["state"] in _ACTIVE
            if active and not self._active:
                self._interval = _INTERVAL_S
            self._active = active
        for name, fields in frame.items():
            if not name.startswith(LANE_OBJECT_PREFIX) or not isinstance(
                fields, Mapping
            ):
                continue
            known = self._lanes.get(name)
            if known is not None and any(
                known.get(field) != value for field, value in fields.items()
            ):
                self._changed_at = now
            self._lanes[name] = {**(known or {}), **fields}

    def read(self, now: float, reading: LaneReading) -> None:
        self._read_at = now
        self._reading = reading
        self._interval = (
            min(self._interval * 2, _LONGEST_INTERVAL_S)
            if self._active and reading is LaneReading.ABSENT
            else _INTERVAL_S
        )
        self._changed_at = None

    def due(self, now: float) -> bool:
        if self._active or self._reading is LaneReading.UNREAD:
            return now - self._read_at >= self._interval
        return self._changed_at is not None and now - self._changed_at >= _SETTLE_S
