"""Read what each toolhead of a Snapmaker U1 is loaded with.

``print_task_config`` holds one list per fact with one entry per toolhead. Its
material comes from the spool's tag, from Spoolman or from a person at the
screen. Its ``filament_exist`` is also true for a toolhead whose sensor is off,
so only the sensors themselves prove that filament is there.

A toolhead is a slot of its own. ``extruder_map_table`` redirects slicer tools
for one print and is left out: these readings never map a slot to a tool.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .station_slots import (
    MAX_STATION_SLOTS,
    PresenceBasis,
    Slot,
    StationUnreadable,
    entry,
    reported_color,
    reported_name,
    reported_spool,
)

_TOOLHEADS = 4
_FEEDERS = ("filament_feed left", "filament_feed right")

SNAPMAKER_U1_OBJECTS: dict[str, list[str] | None] = {
    "print_task_config": [
        "filament_exist",
        "filament_type",
        "filament_vendor",
        "filament_color_rgba",
        "filament_official",
        "filament_spool_id",
    ],
    **{name: None for name in _FEEDERS},
    **{
        f"filament_motion_sensor e{head}_filament": ["enabled", "filament_detected"]
        for head in range(_TOOLHEADS)
    },
}


def _sensed(status: Mapping[str, Any], head: int) -> bool:
    """Whether a sensor sees filament at this toolhead or in its feeder."""
    sensor = status.get(f"filament_motion_sensor e{head}_filament")
    if (
        isinstance(sensor, Mapping)
        and sensor.get("enabled") is True
        and sensor.get("filament_detected") is True
    ):
        return True
    for name in _FEEDERS:
        feeder = status.get(name)
        port = feeder.get(f"extruder{head}") if isinstance(feeder, Mapping) else None
        if (
            isinstance(port, Mapping)
            and port.get("module_exist") is True
            and port.get("filament_detected") is True
        ):
            return True
    return False


def snapmaker_u1_material_slots(status: Mapping[str, Any]) -> list[Slot] | None:
    """Return one slot per toolhead, or ``None`` for a printer that is no U1."""
    config = status.get("print_task_config")
    if not isinstance(config, Mapping) or config.get("filament_exist") is None:
        return None
    present = config["filament_exist"]
    if not isinstance(present, list) or not 0 < len(present) <= MAX_STATION_SLOTS:
        raise StationUnreadable("snapmaker_u1_filament_exist")
    slots: list[Slot] = []
    for head, exists in enumerate(present):
        slot: Slot = {
            "slot_key": f"snapmaker_u1:0:{head + 1}",
            "label": f"Toolhead {head + 1}",
            "state": "unknown",
            "presence_basis": PresenceBasis.UNKNOWN.value,
        }
        slots.append(slot)
        if exists is False:
            slot["state"] = "empty"
            slot["presence_basis"] = PresenceBasis.SENSOR.value
            continue
        if exists is True:
            tagged = entry(config.get("filament_official"), head) is True
            slot["state"] = "loaded"
            slot["presence_basis"] = (
                PresenceBasis.SENSOR
                if _sensed(status, head)
                else PresenceBasis.TAG
                if tagged
                else PresenceBasis.DECLARED
            ).value
        material = reported_name(entry(config.get("filament_type"), head))
        slot["material_type"] = material
        if material is not None:
            slot["material_brand"] = reported_name(
                entry(config.get("filament_vendor"), head)
            )
            slot["color_hex"] = reported_color(
                entry(config.get("filament_color_rgba"), head)
            )
        slot["external_spool_id"] = reported_spool(
            entry(config.get("filament_spool_id"), head)
        )
    return slots
