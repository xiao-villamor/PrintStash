"""Read the QIDI Box of a printer without a ``multi_color_controller``: the Q2.

Its firmware lists the connected Boxes in ``box_extras``, each with the material
of its four slots. Which slots hold filament comes from the runout switch of each
``box_stepper``: 0 with filament, 1 without. The record of a slot outlives the
spool that was in it, so an empty slot shows none.

A Box that is off or starting leaves the list while its saved material stays, so
no listed Box says nothing about the station. Fewer Boxes than switches leaves open
which Box is gone, so then no slot is known.

The slots are the ones of ``qidi_box``: a printer that changes firmware keeps them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .qidi_box import (
    MAX_BOXES,
    SLOTS_PER_BOX,
    QidiFilaments,
    saved_contents,
    saved_variables,
)
from .station_slots import (
    PresenceBasis,
    Slot,
    StationUnreadable,
    entry,
    reported_color,
    reported_name,
)

_LAST_SLOT = MAX_BOXES * SLOTS_PER_BOX

QIDI_BOX_EXTRAS_OBJECTS: dict[str, list[str] | None] = {
    "box_extras": ["boxes"],
    "save_variables": ["variables"],
    **{f"box_stepper slot{index}": ["runout_button"] for index in range(_LAST_SLOT)},
}

_STATES = {0: "loaded", 1: "empty"}


def _switch(status: Mapping[str, Any], index: int) -> object:
    stepper = status.get(f"box_stepper slot{index}")
    return stepper.get("runout_button") if isinstance(stepper, Mapping) else None


def _state(switch: object) -> str:
    return _STATES.get(switch, "unknown") if type(switch) is int else "unknown"


def _contents(
    record: object,
    variables: Mapping[str, Any],
    filaments: QidiFilaments | None,
    index: int,
) -> Slot:
    """The Box's own words, or the numbers older firmware saved instead."""
    if not isinstance(record, Mapping) or not record:
        return saved_contents(variables, filaments, index)
    material = reported_name(record.get("filament_type"))
    return {
        "material_type": material,
        "material_brand": reported_name(record.get("vendor_str"))
        if material is not None
        else None,
        "color_hex": reported_color(entry(record.get("color_rgb_str"), 0)),
    }


def qidi_box_extras_material_slots(
    status: Mapping[str, Any], filaments: QidiFilaments | None = None
) -> list[Slot] | None:
    """Return the slots of every Box, or ``None`` while the printer lists none."""
    extras = status.get("box_extras")
    boxes = extras.get("boxes") if isinstance(extras, Mapping) else None
    if boxes is None or boxes == []:
        return None
    if (
        not isinstance(boxes, list)
        or len(boxes) > MAX_BOXES
        or not all(isinstance(box, Mapping) for box in boxes)
    ):
        raise StationUnreadable("qidi_box_extras_boxes")
    switches = [_switch(status, index) for index in range(_LAST_SLOT)]
    switched = max(
        (
            index // SLOTS_PER_BOX + 1
            for index, on in enumerate(switches)
            if on is not None
        ),
        default=0,
    )
    identified = len(boxes) >= switched
    variables = saved_variables(status)
    slots: list[Slot] = []
    for index in range(max(len(boxes), switched) * SLOTS_PER_BOX):
        unit, position = divmod(index, SLOTS_PER_BOX)
        state = _state(switches[index]) if identified else "unknown"
        slot: Slot = {
            "slot_key": f"qidi_box:{unit}:{position + 1}",
            "label": f"Box {unit + 1} slot {position + 1}",
            "state": state,
            "presence_basis": (
                PresenceBasis.UNKNOWN if state == "unknown" else PresenceBasis.SENSOR
            ).value,
        }
        if identified and state != "empty":
            record = entry(boxes[unit].get("filament_info"), position)
            slot |= _contents(record, variables, filaments, index)
        slots.append(slot)
    return slots
