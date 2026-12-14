"""Read QIDI Box feed occupancy from merged Moonraker printer objects.

QIDI's Klipper build exposes the Box through the ``multi_color_controller``
object. Each slot reports whether a spool is inserted. FilaMan can record the
spool number it assigned to a slot in ``save_variables`` as ``spool_slot<n>``.

Klipper sends a changed top-level field of an object whole, so the caller
passes the merged objects rather than a single delta. Only the single-Box
layout has been observed. Any other layout yields no slots instead of a guess.

The occupancy sensor is physical evidence. The FilaMan number is not: FilaMan
may use a different inventory than PrintStash, so the number stays a
reference. These observations never map a slot to a slicer tool.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

QIDI_BOX_OBJECTS: dict[str, list[str] | None] = {
    "multi_color_controller": None,
    "save_variables": ["variables"],
}

_SLOTS_PER_BOX = 4


def qidi_box_material_slots(
    status: Mapping[str, Any],
) -> list[dict[str, Any]] | None:
    """Return the Box slots, ``[]`` for an unsupported layout, or ``None``.

    ``None`` means the printer reports no QIDI Box controller at all.
    """
    controller = status.get("multi_color_controller")
    if not isinstance(controller, Mapping) or not controller:
        return None
    box = controller.get("box")
    if controller.get("box_count") != 1 or not isinstance(box, Mapping):
        return []
    online = box.get("box0_is_online") == 1
    saved = status.get("save_variables")
    variables = saved.get("variables") if isinstance(saved, Mapping) else None
    slots: list[dict[str, Any]] = []
    for index in range(_SLOTS_PER_BOX):
        inserted = box.get(f"box0_box_inserted_{index}")
        if not online or type(inserted) is not int or inserted not in (0, 1):
            state = "unknown"
        else:
            state = "loaded" if inserted == 1 else "empty"
        number = (
            variables.get(f"spool_slot{index}")
            if state == "loaded" and isinstance(variables, Mapping)
            else None
        )
        slots.append(
            {
                "slot_key": f"qidi_box:0:{index + 1}",
                "label": f"Box 1 slot {index + 1}",
                "state": state,
                "external_spool_id": number
                if type(number) is int and number > 0
                else None,
            }
        )
    return slots
