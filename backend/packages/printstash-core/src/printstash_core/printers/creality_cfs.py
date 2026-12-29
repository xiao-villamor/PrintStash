"""Read Creality CFS slots from the Klipper ``box`` object of a K2 printer.

The raw object identifies the owner's hardware: it carries the unit serial
number and the full RFID record of each tagged spool. ``creality_cfs_report``
keeps only the facts PrintStash shows, so a raw frame never leaves the
Moonraker client.

Material and color can outlive the spool that supplied them. Only ``vender``
is occupancy evidence: a tag record or ``unknown`` means a spool is present.
Some firmware reports ``none`` for an untagged spool as well as for an empty
slot, so ``none`` stays unknown until hardware captures tell them apart.

A slot is identified by its unit and physical position. ``map`` redirects
slots for a print job and can point two of them at one position.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .station_slots import reported_text

_UNITS = ("T1", "T2", "T3", "T4")
_POSITIONS = ("A", "B", "C", "D")
_ABSENT = frozenset({"", "-1", "none"})
_COLOR = re.compile(r"0([0-9A-Fa-f]{6})")

CREALITY_CFS_OBJECTS: dict[str, list[str] | None] = {
    "box": ["same_material", *_UNITS],
}


def _reported(value: object) -> str | None:
    text = reported_text(value)
    return None if text.lower() in _ABSENT else text


def _entry(unit: Mapping[str, Any], field: str, index: int) -> str | None:
    values = unit.get(field)
    if not isinstance(values, list) or index >= len(values):
        return None
    return _reported(values[index])


def _unit_report(unit: Mapping[str, Any]) -> list[dict[str, str | None]]:
    if unit.get("state") != "connect":
        return []
    slots: list[dict[str, str | None]] = []
    for index in range(len(_POSITIONS)):
        if _entry(unit, "vender", index) is None:
            slots.append({"state": "unknown", "material_code": None, "color": None})
            continue
        color = _COLOR.fullmatch(_entry(unit, "color_value", index) or "")
        slots.append(
            {
                "state": "loaded",
                "material_code": _entry(unit, "material_type", index),
                "color": color[1].upper() if color else None,
            }
        )
    return slots


def _material_names(groups: list[Any]) -> dict[str, str]:
    names: dict[str, str] = {}
    for group in groups:
        if not isinstance(group, list) or len(group) < 4:
            continue
        code, name = _reported(group[0]), _reported(group[3])
        if code is not None and name is not None:
            names[code] = name
    return names


def creality_cfs_report(box: object) -> dict[str, Any]:
    """Reduce one raw ``box`` frame to the CFS facts it carries.

    Klipper sends a changed top-level field whole and answers ``None`` for a
    field the printer lacks, so an omitted field means this frame said nothing.
    """
    if not isinstance(box, Mapping):
        return {}
    report: dict[str, Any] = {
        name: _unit_report(unit)
        for name in _UNITS
        if isinstance(unit := box.get(name), Mapping)
    }
    groups = box.get("same_material")
    if isinstance(groups, list):
        report["materials"] = _material_names(groups)
    return report


def creality_cfs_material_slots(
    status: Mapping[str, Any],
) -> list[dict[str, Any]] | None:
    """Return the slots of every connected unit from merged CFS reports.

    ``None`` means the printer reports no CFS units at all. An empty list
    means it supports them and none is connected.
    """
    report = status.get("box")
    if not isinstance(report, Mapping) or not any(name in report for name in _UNITS):
        return None
    materials = report.get("materials", {})
    return [
        {
            "slot_key": f"creality_cfs:{number}:{position}",
            "label": f"CFS {number} slot {position}",
            "state": slot["state"],
            "material_type": materials.get(slot["material_code"]),
            "color_hex": slot["color"],
        }
        for number, name in enumerate(_UNITS, start=1)
        for position, slot in zip(_POSITIONS, report.get(name, []), strict=False)
    ]
