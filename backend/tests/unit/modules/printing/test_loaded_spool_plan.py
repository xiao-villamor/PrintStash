"""A loaded spool plan requires an explicit tool-to-slot mapping."""

import pytest

from app.modules.printing.loaded_spool_plan import (
    LoadedSlot,
    SlotState,
    match_loaded_slot,
)


def test_explicit_mapping_returns_the_physical_slot() -> None:
    slots = [
        LoadedSlot("left", "Left feed", (0,), "loaded", 2, "PLA"),
        LoadedSlot("right", "Right feed", (1,), "loaded", 3, "PETG"),
    ]

    result = match_loaded_slot(1, " petg ", slots)

    assert result.state == "matched"
    assert result.slot == slots[1]


def test_shared_feeder_does_not_guess_a_tray() -> None:
    slots = [LoadedSlot("tray1", "Tray 1", (), "loaded", 5, "PETG")]

    assert match_loaded_slot(1, "PETG", slots).state == "unmapped"


def test_duplicate_mapping_is_ambiguous() -> None:
    slots = [
        LoadedSlot("feed1", "Feed 1", (0,), "loaded", 4, "PETG"),
        LoadedSlot("feed2", "Feed 2", (0,), "loaded", 5, "PETG"),
    ]

    assert match_loaded_slot(0, "PETG", slots).state == "unmapped"


@pytest.mark.parametrize("state", ["empty", "unknown", "stale"])
def test_unconfirmed_slot_cannot_supply_a_spool(state: SlotState) -> None:
    slot = LoadedSlot("feed1", "Feed 1", (0,), state, 4, "PETG")

    assert match_loaded_slot(0, "PETG", [slot]).state == "unavailable"


def test_mismatch_keeps_the_physical_slot_visible() -> None:
    slot = LoadedSlot("feed1", "Feed 1", (0,), "loaded", 4, "PLA")

    result = match_loaded_slot(0, "PETG", [slot])

    assert result.state == "material_mismatch"
    assert result.slot == slot


def test_an_unresolved_catalog_id_is_not_preselected() -> None:
    slot = LoadedSlot("feed1", "Feed 1", (0,), "loaded", None, "PETG")

    assert match_loaded_slot(0, "PETG", [slot]).state == "unknown_spool"
