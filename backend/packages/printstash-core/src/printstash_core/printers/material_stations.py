"""Find the multi-material station a Klipper printer has and read its slots.

Every reader describes slots with the same keys, and what a printer does not say
stays ``None``. The raw objects can identify the owner's spools and hardware, so
``StationTracker`` keeps them to itself and passes on the slots alone. A printer
has one station at a time: the first reader in ``_READERS`` that finds its own
wins. Lanes written to Moonraker's database speak only when no object does.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from .creality_cfs import (
    CREALITY_CFS_OBJECTS,
    creality_cfs_material_slots,
    creality_cfs_report,
)
from .happy_hare import HAPPY_HARE_OBJECTS, happy_hare_material_slots
from .moonraker_lanes import (
    LANE_CHANGER,
    LANE_OBJECT_FIELDS,
    LANE_OBJECT_PREFIX,
    LaneReading,
    lane_material_slots,
)
from .qidi_box import QIDI_BOX_OBJECTS, QidiFilaments, qidi_box_material_slots
from .qidi_box_extras import (
    QIDI_BOX_EXTRAS_OBJECTS,
    qidi_box_extras_material_slots,
)
from .snapmaker_u1 import SNAPMAKER_U1_OBJECTS, snapmaker_u1_material_slots
from .station_slots import MAX_STATION_SLOTS, Slot, StationUnreadable

STATION_STATUS_KEY = "material_station"


class MaterialStation(StrEnum):
    QIDI_BOX = "qidi_box"
    CREALITY_CFS = "creality_cfs"
    SNAPMAKER_U1 = "snapmaker_u1"
    HAPPY_HARE = "happy_hare"
    MOONRAKER_LANES = "moonraker_lanes"
    FLASHFORGE_STATION = "flashforge_station"
    ELEGOO_CANVAS = "elegoo_canvas"


@dataclass(frozen=True, slots=True)
class StationSlots:
    """The printer has this station, and these are all its slots."""

    station: MaterialStation
    slots: tuple[Slot, ...]


@dataclass(frozen=True, slots=True)
class NoStation:
    """The printer answered and has no station PrintStash reads."""


@dataclass(frozen=True, slots=True)
class StationUnread:
    """The printer could not say, so earlier slots are out of date, not gone."""


StationReport = StationSlots | NoStation | StationUnread


@dataclass(frozen=True, slots=True)
class _StationReader:
    """``needs`` is the object without which a printer cannot have the station.

    A station that ``goes_silent`` names no slots while it is off, so a printer
    that lists its object and says nothing has an unread station, not none.
    """

    station: MaterialStation
    needs: str
    objects: Mapping[str, list[str] | None]
    read: Callable[[Mapping[str, Any], QidiFilaments | None], list[Slot] | None]
    goes_silent: bool = False


def _read_cfs(
    status: Mapping[str, Any], _filaments: QidiFilaments | None
) -> list[Slot] | None:
    return creality_cfs_material_slots({"box": creality_cfs_report(status.get("box"))})


_READERS = (
    _StationReader(
        MaterialStation.QIDI_BOX,
        "multi_color_controller",
        QIDI_BOX_OBJECTS,
        qidi_box_material_slots,
    ),
    _StationReader(
        MaterialStation.QIDI_BOX,
        "box_extras",
        QIDI_BOX_EXTRAS_OBJECTS,
        qidi_box_extras_material_slots,
        goes_silent=True,
    ),
    _StationReader(
        MaterialStation.CREALITY_CFS, "box", CREALITY_CFS_OBJECTS, _read_cfs
    ),
    _StationReader(
        MaterialStation.SNAPMAKER_U1,
        "print_task_config",
        SNAPMAKER_U1_OBJECTS,
        lambda status, _filaments: snapmaker_u1_material_slots(status),
    ),
    _StationReader(
        MaterialStation.HAPPY_HARE,
        "mmu",
        HAPPY_HARE_OBJECTS,
        lambda status, _filaments: happy_hare_material_slots(status),
    ),
)


class StationTracker:
    """One subscription's station readings, merged from Klipper's partial frames."""

    def __init__(self) -> None:
        self._readers: tuple[_StationReader, ...] = ()
        self._announced = False
        self._ready = False
        self._reported = False
        self._objects: dict[str, list[str] | None] = {}
        self._status: dict[str, dict[str, Any]] = {}
        self._lanes: StationReport = NoStation()
        self._lane_changer = False
        self.qidi_filaments: QidiFilaments | None = None

    def announce(self, names: Collection[str] | None) -> None:
        """Start over with the objects the printer lists, or ``None`` if unread.

        Without a list every station is asked for, since Klipper answers nothing
        for an object it lacks. Only a list can prove that there is no station.
        """
        listed = None if names is None else frozenset(names)
        self._announced = listed is not None
        self._ready = False
        self._reported = False
        self._readers = tuple(
            row for row in _READERS if listed is None or row.needs in listed
        )
        self._objects = {
            name: fields
            for reader in self._readers
            for name, fields in reader.objects.items()
            if listed is None or name in listed
        }
        known = listed or frozenset()
        lanes = sorted(name for name in known if name.startswith(LANE_OBJECT_PREFIX))
        self._lane_changer = LANE_CHANGER in known or bool(lanes)
        if not self._readers:
            self._objects = {
                name: LANE_OBJECT_FIELDS for name in lanes[:MAX_STATION_SLOTS]
            }
        self._status = {}
        self._lanes = NoStation()
        self.qidi_filaments = None

    @property
    def objects(self) -> Mapping[str, list[str] | None]:
        """What to subscribe to: no object this printer left out of its list."""
        return self._objects

    @property
    def may_have_qidi_box(self) -> bool:
        return any(row.station is MaterialStation.QIDI_BOX for row in self._readers)

    @property
    def reads_lanes(self) -> bool:
        """Whether ``lane_data`` may be the only place that names a station."""
        return not self._announced or not self._readers

    def hear_lanes(self, written: object | None) -> LaneReading:
        """Take the lanes as written, or ``None`` when nobody wrote any.

        A lane changer clears the list while it starts, so its missing lanes are
        unread, not gone.
        """
        if written is None or written == {}:
            self._lanes = StationUnread() if self._lane_changer else NoStation()
        else:
            try:
                slots = lane_material_slots(written)
            except StationUnreadable:
                self._lanes = StationUnread()
            else:
                self._lanes = StationSlots(
                    MaterialStation.MOONRAKER_LANES, tuple(slots)
                )
        self._reported = False
        match self._lanes:
            case StationSlots():
                return LaneReading.WRITTEN
            case NoStation():
                return LaneReading.ABSENT
            case StationUnread():
                return LaneReading.UNREAD

    def lose_lanes(self) -> LaneReading:
        """The list could not be read."""
        self._lanes = StationUnread()
        self._reported = False
        return LaneReading.UNREAD

    def absorb(self, frame: Mapping[str, Any]) -> dict[str, Any]:
        """Take the station's objects out of a frame and add what they now say."""
        status = dict(frame)
        webhooks = status.get("webhooks")
        if isinstance(webhooks, Mapping) and "state" in webhooks:
            self._ready = webhooks["state"] == "ready"
        touched = False
        for name in self._objects:
            fields = status.pop(name, None)
            if isinstance(fields, Mapping):
                self._status.setdefault(name, {}).update(fields)
                touched = True
        if touched or not self._reported:
            self._reported = True
            status[STATION_STATUS_KEY] = self._report()
        return status

    def _report(self) -> StationReport:
        """What the merged objects say now.

        Klipper lists few objects while it starts or after a configuration error,
        so only a ready printer can be said to have no station.
        """
        silent = False
        for reader in self._readers:
            try:
                slots = reader.read(self._status, self.qidi_filaments)
            except StationUnreadable:
                return StationUnread()
            if slots is None:
                silent |= reader.goes_silent
                continue
            if len(slots) > MAX_STATION_SLOTS:
                return StationUnread()
            return StationSlots(reader.station, tuple(slots))
        unproven = silent or not self._announced
        if not self._ready or (unproven and self._lanes == NoStation()):
            return StationUnread()
        return self._lanes
