"""Read the gates of a Happy Hare unit from its Klipper ``mmu`` object.

Other firmware publishes an ``mmu`` object of the same shape, such as Rinkhals
for the Anycubic ACE, so the object is recognized by its fields and not taken as
proof of Happy Hare. Its lists hold one entry per gate, numbered from 0.

A gate says it is available after a sensor saw it or after a person said so, and
the object does not tell which. Rinkhals fills ``gate_spool_id`` with numbers of
its own and leaves ``spoolman_support`` off, so a number counts only with
Spoolman on.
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

HAPPY_HARE_OBJECTS: dict[str, list[str] | None] = {
    "mmu": [
        "num_gates",
        "gate_status",
        "gate_material",
        "gate_vendor",
        "gate_color",
        "gate_color_rgb",
        "gate_spool_id",
        "spoolman_support",
    ],
}

_STATES = {0: "empty", 1: "loaded", 2: "loaded"}
_SPOOLMAN_MODES = frozenset({"readonly", "push", "pull"})


def _color(mmu: Mapping[str, Any], gate: int) -> str | None:
    """The gate's color, from its RGB fractions when it is a color name."""
    named = reported_name(entry(mmu.get("gate_color"), gate))
    if named is None:
        return None
    if (color := reported_color(named)) is not None:
        return color
    rgb = entry(mmu.get("gate_color_rgb"), gate)
    if not isinstance(rgb, list) or len(rgb) != 3:
        return None
    if any(type(part) not in (int, float) or not 0 <= part <= 1 for part in rgb):
        return None
    return "".join(f"{round(part * 255):02X}" for part in rgb)


def happy_hare_material_slots(status: Mapping[str, Any]) -> list[Slot] | None:
    """Return one slot per gate, or ``None`` when no such unit is set up."""
    mmu = status.get("mmu")
    if not isinstance(mmu, Mapping) or not mmu.get("num_gates"):
        return None
    gates, states = mmu["num_gates"], mmu.get("gate_status")
    if (
        type(gates) is not int
        or not 0 < gates <= MAX_STATION_SLOTS
        or not isinstance(states, list)
    ):
        raise StationUnreadable("happy_hare_gates")
    uses_spoolman = mmu.get("spoolman_support") in _SPOOLMAN_MODES
    slots: list[Slot] = []
    for gate in range(gates):
        reported = entry(states, gate)
        state = _STATES.get(reported) if type(reported) is int else None
        slot: Slot = {
            "slot_key": f"happy_hare:0:{gate}",
            "label": f"Gate {gate}",
            "state": state or "unknown",
            "presence_basis": PresenceBasis.UNKNOWN.value,
        }
        slots.append(slot)
        if state == "empty":
            continue
        material = reported_name(entry(mmu.get("gate_material"), gate))
        slot["material_type"] = material
        if material is not None:
            slot["material_brand"] = reported_name(entry(mmu.get("gate_vendor"), gate))
            slot["color_hex"] = _color(mmu, gate)
        if uses_spoolman:
            slot["external_spool_id"] = reported_spool(
                entry(mmu.get("gate_spool_id"), gate)
            )
    return slots
