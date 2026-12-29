"""Follow the CFS of a printer with stock Creality firmware over port 9999.

The printer says in its greeting whether a CFS is connected and describes the
slots only when asked, so ``CfsWatch`` decides when to ask on the connection that
already follows the status: once a minute, or sooner after the printer mentions
that a slot or a unit changed. An answer that never comes, or that has another
shape, is unread: earlier slots are out of date, not gone.

A slot's ``state`` is 0 without filament, 1 with filament the printer did not
recognise and 2 with a spool it read by its tag. No Creality document says so:
their slicer's source and public recordings agree on it. Material and color can
stay in an empty slot, so it shows none.

An answer carries unit serial numbers. Only the slots leave this module.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from typing import Any

from .material_stations import (
    STATION_STATUS_KEY,
    MaterialStation,
    NoStation,
    StationReport,
    StationSlots,
    StationUnread,
)
from .station_slots import (
    PresenceBasis,
    Slot,
    StationUnreadable,
    entry,
    reported_name,
)

QUESTION = json.dumps({"method": "get", "params": {"boxsInfo": 1}})

_ASK_EVERY_S = 60.0
_ASK_AFTER_CHANGE_S = 10.0
_ANSWER_WITHIN_S = 15.0

_UNITS = range(1, 5)
_POSITIONS = ("A", "B", "C", "D")
_COLOR = re.compile(r"#0?([0-9A-Fa-f]{6})")
_CFS_UNIT = 0
_EXTERNAL_HOLDER = 1
_SPOOL_RACK = "RACK030"
"""A rack without a feeder, which the printer lists as if it were a CFS."""


def _color(value: object) -> str | None:
    match = _COLOR.fullmatch(value) if isinstance(value, str) else None
    return match[1].upper() if match else None


def _contents(record: Mapping[str, Any]) -> Slot:
    material = reported_name(record.get("type"))
    return {
        "material_type": material,
        "material_brand": reported_name(record.get("vendor"))
        if material is not None
        else None,
        "color_hex": _color(record.get("color")),
    }


def _numbered(rows: object, allowed: range) -> dict[int, Mapping[str, Any]]:
    """Rows by their ``id``. One without a valid id of its own proves nothing."""
    if not isinstance(rows, list):
        raise StationUnreadable("creality_cfs_list")
    numbered: dict[int, Mapping[str, Any]] = {}
    for row in rows:
        number = row.get("id") if isinstance(row, Mapping) else None
        if type(number) is not int or number not in allowed or number in numbered:
            raise StationUnreadable("creality_cfs_id")
        numbered[number] = row
    return numbered


def _presence(record: Mapping[str, Any], contents: Slot) -> tuple[str, PresenceBasis]:
    match record.get("state"):
        case bool():
            return "unknown", PresenceBasis.UNKNOWN
        case 0:
            return "empty", PresenceBasis.UNKNOWN
        case 1 if record.get("editStatus") != 0 or any(contents.values()):
            return "loaded", PresenceBasis.UNKNOWN
        case 2:
            return "loaded", PresenceBasis.TAG
        case _:
            return "unknown", PresenceBasis.UNKNOWN


def _unit_slots(number: int, unit: Mapping[str, Any]) -> list[Slot]:
    """The four slots of one unit, unknown while the unit does not say it is on."""
    connected = unit.get("state") == 1
    records = _numbered(unit.get("materials"), range(4)) if connected else {}
    slots: list[Slot] = []
    for index, position in enumerate(_POSITIONS):
        record = records.get(index, {})
        contents = _contents(record)
        state, basis = _presence(record, contents)
        slot: Slot = {
            "slot_key": f"{MaterialStation.CREALITY_CFS.value}:{number}:{position}",
            "label": f"CFS {number} slot {position}",
            "state": state,
            "presence_basis": basis.value,
        }
        slots.append(slot if state == "empty" else slot | contents)
    return slots


def _external_spool(holder: Mapping[str, Any]) -> list[Slot]:
    """The spool on the holder, which no sensor sees, when a person named it."""
    record = entry(holder.get("materials"), 0)
    contents = _contents(record) if isinstance(record, Mapping) else {}
    if contents.get("material_type") is None:
        return []
    return [
        {
            "slot_key": f"{MaterialStation.CREALITY_CFS.value}:external",
            "label": "External spool",
            "state": "unknown",
            "presence_basis": PresenceBasis.DECLARED.value,
            **contents,
        }
    ]


def creality_lan_cfs_slots(boxes: Mapping[str, Any]) -> tuple[Slot, ...]:
    """Every slot of one answer. A layout it does not know raises."""
    listed = boxes.get("materialBoxs")
    if not isinstance(listed, list) or boxes.get("cfsName") == _SPOOL_RACK:
        raise StationUnreadable("creality_cfs_boxes")
    units: list[object] = []
    external: list[Slot] = []
    for box in listed:
        kind = box.get("type") if isinstance(box, Mapping) else None
        if type(kind) is not int or kind not in (_CFS_UNIT, _EXTERNAL_HOLDER):
            raise StationUnreadable("creality_cfs_kind")
        if kind == _CFS_UNIT:
            units.append(box)
        elif not external:
            external = _external_spool(box)
    numbered = _numbered(units, _UNITS)
    if not numbered:
        raise StationUnreadable("creality_cfs_units")
    slots = [
        slot
        for number in sorted(numbered)
        for slot in _unit_slots(number, numbered[number])
    ]
    return (*slots, *external)


def _described(boxes: Mapping[str, Any]) -> StationReport:
    try:
        return StationSlots(MaterialStation.CREALITY_CFS, creality_lan_cfs_slots(boxes))
    except StationUnreadable:
        return StationUnread()


class CfsWatch:
    """What one status connection knows about the CFS, and when to ask again."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._connected = False
        self._ask_at: float | None = None
        self._asked_at: float | None = None
        self._waiting = False
        self._mentioned: dict[tuple[object, ...], tuple[int | None, ...]] = {}
        self._report: StationReport | None = None
        self._told: StationReport | None = None

    def hear(self, frame: Mapping[str, object]) -> None:
        """Take what one message says about the CFS. Most say nothing."""
        connected = frame.get("cfsConnect")
        if type(connected) is int:
            self._hear_connection(connected != 0)
        if self._waiting and isinstance(boxes := frame.get("boxsInfo"), Mapping):
            if "materialBoxs" in boxes:
                self._hear_answer(boxes)
        elif self._hears_change(frame):
            self._ask_soon()

    def question(self) -> str | None:
        """What to send now, or ``None`` while there is nothing to ask."""
        now = self._clock()
        if self._waiting and self._asked_at is not None:
            if now - self._asked_at < _ANSWER_WITHIN_S:
                return None
            self._waiting = False
            self._report = StationUnread()
        if not self._connected or self._ask_at is None or now < self._ask_at:
            return None
        self._waiting = True
        self._asked_at = now
        self._ask_at = now + _ASK_EVERY_S
        return QUESTION

    @property
    def has_news(self) -> bool:
        return self._report != self._told

    def status(self) -> dict[str, Any]:
        """The station for this status, or nothing until the first answer.

        A printer that mentions no CFS leaves the slots of an earlier connection
        unread.
        """
        self._told = self._report
        if self._report is None:
            return {} if self._connected else {STATION_STATUS_KEY: StationUnread()}
        return {STATION_STATUS_KEY: self._report}

    def _hear_connection(self, connected: bool) -> None:
        if connected and not self._connected:
            self._ask_soon()
        elif not connected:
            self._waiting = False
            self._ask_at = None
            self._report = NoStation()
        self._connected = connected

    def _hear_answer(self, boxes: Mapping[str, Any]) -> None:
        self._waiting = False
        self._report = _described(boxes)

    def _hears_change(self, frame: Mapping[str, object]) -> bool:
        """Whether a slot, a unit or an unasked list says something new.

        A message about a slot repeats while a print uses its spool, so only its
        state counts and not how much filament is left. An unasked list can be the
        answer to another client, and asking after each would set both off.
        """
        boxes = frame.get("boxsInfo")
        changed = (
            isinstance(boxes, Mapping)
            and "materialBoxs" in boxes
            and _described(boxes) != self._report
        )
        for kind, names in (
            ("materialState", ("boxId", "materialId")),
            ("boxState", ("id",)),
        ):
            said = frame.get(kind)
            if not isinstance(said, Mapping):
                continue
            place = tuple(said.get(name) for name in names)
            if not all(type(part) is int and 0 <= part <= 4 for part in place):
                continue
            facts = tuple(
                value if type(value := said.get(name)) is int else None
                for name in ("state", "editStatus")
            )
            changed |= self._mentioned.get((kind, *place)) != facts
            self._mentioned[(kind, *place)] = facts
        return changed

    def _ask_soon(self) -> None:
        """Bring the next question forward, but never right behind the last one."""
        now = self._clock()
        earliest = (
            now if self._asked_at is None else self._asked_at + _ASK_AFTER_CHANGE_S
        )
        due = max(now, earliest)
        self._ask_at = due if self._ask_at is None else min(self._ask_at, due)
