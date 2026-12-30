"""Read what each QIDI Box slot holds from merged Moonraker printer objects.

QIDI's Klipper build exposes the Box through the ``multi_color_controller``
object. Two signals tell whether a slot holds a spool: the controller's own flag
and the runout switch of the slot's ``box_stepper``. Nobody has measured which
one to trust, so a slot whose signals disagree is unknown.

The material a person chose for a slot lives in ``save_variables``. Older
firmware saves numbers that the printer's own filament list explains. Newer
firmware saves text, and the controller spells the names out.

FilaMan can record the spool number it assigned to a slot of the first Box as
``spool_slot<n>``. It may use a different inventory than PrintStash, so the
number stays a reference. These observations never map a slot to a slicer tool.
"""

from __future__ import annotations

import configparser
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .station_slots import (
    MAX_NUMBER_DIGITS,
    PresenceBasis,
    Slot,
    StationUnreadable,
    entry,
    reported_color,
    reported_name,
    reported_spool,
)

SLOTS_PER_BOX = 4
MAX_BOXES = 4

QIDI_BOX_OBJECTS: dict[str, list[str] | None] = {
    "multi_color_controller": ["box_count", "box", "extra"],
    "save_variables": ["variables"],
    **{
        f"box_stepper slot{index}": ["runout_button"]
        for index in range(MAX_BOXES * SLOTS_PER_BOX)
    },
}

QIDI_FILAMENTS_PATH = "/server/files/config/officiall_filas_list.cfg"

_NUMBER = re.compile(rf"\d{{1,{MAX_NUMBER_DIGITS}}}")
_FILAMENT_SECTION = re.compile(rf"fila({_NUMBER.pattern})")


@dataclass(frozen=True, slots=True)
class QidiFilaments:
    """The printer's own names for the numbers it saves per slot."""

    materials: Mapping[int, str]
    vendors: Mapping[int, str]
    colors: Mapping[int, str]


def parse_qidi_filaments(text: str) -> QidiFilaments | None:
    """Read the printer's filament list, or ``None`` if it is not one."""
    parser = configparser.ConfigParser(
        interpolation=None, strict=False, empty_lines_in_values=False
    )
    try:
        parser.read_string(text)
    except configparser.Error:
        return None

    def numbered(section: str) -> dict[int, str]:
        if not parser.has_section(section):
            return {}
        return {
            int(key): value
            for key, value in parser.items(section)
            if _NUMBER.fullmatch(key) and value
        }

    materials = {
        int(match[1]): material
        for section in parser.sections()
        if (match := _FILAMENT_SECTION.fullmatch(section))
        and (material := parser.get(section, "type", fallback=""))
    }
    return QidiFilaments(materials, numbered("vendor_list"), numbered("colordict"))


def _presence(box: Mapping[str, Any], unit: int, position: int, stepper: object) -> str:
    if box.get(f"box{unit}_is_online") != 1:
        return "unknown"
    inserted = box.get(f"box{unit}_box_inserted_{position}")
    if type(inserted) is not int or inserted not in (0, 1):
        return "unknown"
    runout = stepper.get("runout_button") if isinstance(stepper, Mapping) else None
    if runout is not None and (
        type(runout) is not int or runout not in (0, 1) or runout == inserted
    ):
        return "unknown"
    return "loaded" if inserted else "empty"


def _named(names: Mapping[int, str], number: object) -> str | None:
    return names.get(number) if type(number) is int else None


def saved_contents(
    variables: Mapping[str, Any], filaments: QidiFilaments | None, index: int
) -> Slot:
    """What the saved numbers of one slot mean, or just its saved color."""
    color = variables.get(f"color_slot{index}")
    if type(color) is int:
        color = filaments and filaments.colors.get(color)
    else:
        color = entry(color, 0)
    material = brand = None
    if filaments is not None:
        material = _named(filaments.materials, variables.get(f"filament_slot{index}"))
        brand = _named(filaments.vendors, variables.get(f"vendor_slot{index}"))
    return {
        "material_type": material,
        "material_brand": brand if material is not None else None,
        "color_hex": reported_color(color),
    }


def saved_variables(status: Mapping[str, Any]) -> Mapping[str, Any]:
    saved = status.get("save_variables")
    variables = saved.get("variables") if isinstance(saved, Mapping) else None
    return variables if isinstance(variables, Mapping) else {}


def _contents(
    box: Mapping[str, Any],
    variables: Mapping[str, Any],
    filaments: QidiFilaments | None,
    unit: int,
    position: int,
) -> Slot:
    index = unit * SLOTS_PER_BOX + position
    contents = saved_contents(variables, filaments, index)
    if isinstance(variables.get(f"filament_slot{index}"), str):
        prefix = f"box{unit}_filament_info_{position}_"
        material = reported_name(box.get(f"{prefix}filament_type"))
        brand = reported_name(box.get(f"{prefix}vendor_str"))
        contents["material_type"] = material
        contents["material_brand"] = brand if material is not None else None
    return contents


def _external_spool(controller: Mapping[str, Any]) -> list[Slot]:
    """The spool beside the Box, which no sensor sees, when a person named it."""
    extra = controller.get("extra")
    info = extra.get("filament_info") if isinstance(extra, Mapping) else None
    if not isinstance(info, Mapping):
        return []
    material = reported_name(info.get("filament_type"))
    if material is None:
        return []
    return [
        {
            "slot_key": "qidi_box:external",
            "label": "External spool",
            "state": "unknown",
            "presence_basis": PresenceBasis.DECLARED.value,
            "material_type": material,
            "material_brand": reported_name(info.get("vendor_str")),
            "color_hex": reported_color(entry(info.get("color_rgb_str"), 0)),
        }
    ]


def qidi_box_material_slots(
    status: Mapping[str, Any], filaments: QidiFilaments | None = None
) -> list[Slot] | None:
    """Return the slots of every Box, or ``None`` without a QIDI Box controller.

    A controller that counts no Box has none connected. Any other layout it does
    not explain raises ``StationUnreadable``.
    """
    controller = status.get("multi_color_controller")
    if not isinstance(controller, Mapping) or all(
        value is None for value in controller.values()
    ):
        return None
    box, count = controller.get("box"), controller.get("box_count")
    if type(count) is not int or not 0 <= count <= MAX_BOXES:
        raise StationUnreadable("qidi_box_count")
    if count == 0:
        return _external_spool(controller)
    if not isinstance(box, Mapping):
        raise StationUnreadable("qidi_box_slots")
    variables = saved_variables(status)
    slots: list[Slot] = []
    for index in range(count * SLOTS_PER_BOX):
        unit, position = divmod(index, SLOTS_PER_BOX)
        state = _presence(box, unit, position, status.get(f"box_stepper slot{index}"))
        online = box.get(f"box{unit}_is_online") == 1
        slot: Slot = {
            "slot_key": f"qidi_box:{unit}:{position + 1}",
            "label": f"Box {unit + 1} slot {position + 1}",
            "state": state,
            "presence_basis": (
                PresenceBasis.UNKNOWN if state == "unknown" else PresenceBasis.SENSOR
            ).value,
            "external_spool_id": None,
        }
        if online and state != "empty":
            slot |= _contents(box, variables, filaments, unit, position)
        if state == "loaded" and unit == 0:
            slot["external_spool_id"] = reported_spool(
                variables.get(f"spool_slot{index}")
            )
        slots.append(slot)
    return slots + _external_spool(controller)
