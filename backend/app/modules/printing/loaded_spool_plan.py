"""Project explicit printer tool mappings onto the spools they can supply."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.modules.printing.feed_fit import normalise

SlotState = Literal["loaded", "empty", "unknown", "stale"]
MatchState = Literal[
    "matched", "unmapped", "unavailable", "material_mismatch", "unknown_spool"
]


@dataclass(frozen=True)
class LoadedSlot:
    key: str
    label: str
    tool_indexes: tuple[int, ...]
    state: SlotState
    spool_id: int | None = None
    material: str | None = None
    spool_name: str | None = None
    spool_filament_id: int | None = None
    color_hex: str | None = None
    remaining_weight_g: float | None = None


@dataclass(frozen=True)
class LoadedSlotMatch:
    state: MatchState
    slot: LoadedSlot | None = None


def match_loaded_slot(
    tool_index: int, material: str, slots: Sequence[LoadedSlot]
) -> LoadedSlotMatch:
    bound = [slot for slot in slots if tool_index in slot.tool_indexes]
    if len(bound) != 1:
        return LoadedSlotMatch("unmapped")
    slot = bound[0]
    if slot.state != "loaded":
        return LoadedSlotMatch("unavailable", slot)
    if slot.spool_id is None or not slot.material:
        return LoadedSlotMatch("unknown_spool", slot)
    if normalise(material) != normalise(slot.material):
        return LoadedSlotMatch("material_mismatch", slot)
    return LoadedSlotMatch("matched", slot)
