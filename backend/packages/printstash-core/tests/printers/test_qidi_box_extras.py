"""A QIDI Q2 names the slots of its Box without a Box controller."""

from __future__ import annotations

from typing import Any

import pytest

from printstash_core.printers.qidi_box import QidiFilaments
from printstash_core.printers.qidi_box_extras import qidi_box_extras_material_slots
from printstash_core.printers.station_slots import StationUnreadable

_FILAMENTS = QidiFilaments({8: "PETG"}, {1: "QIDI"}, {5: "#E8590C"})
_RECORD: dict[str, Any] = {
    "vendor_str": "Sample Maker",
    "filament_str": "Sample",
    "filament_type": "PLA",
    "color_rgb_str": ["#1F6FEB"],
    "min_temp": 200,
    "max_temp": 220,
}
_OLD_CODES: dict[str, object] = {
    "filament_slot0": 8,
    "vendor_slot0": 1,
    "color_slot0": 5,
}


def _status(
    *switches: object,
    record: object = _RECORD,
    boxes: int = 1,
    variables: dict[str, object] | None = None,
) -> dict[str, Any]:
    return {
        "box_extras": {"boxes": [{"filament_info": [record] * 4}] * boxes},
        "save_variables": {"variables": variables or {}},
        **{
            f"box_stepper slot{index}": {"runout_button": switch}
            for index, switch in enumerate(switches)
        },
    }


def _slots(
    status: dict[str, Any], filaments: QidiFilaments | None = None
) -> list[dict[str, Any]]:
    slots = qidi_box_extras_material_slots(status, filaments)
    assert slots is not None
    return slots


def _material(slot: dict[str, Any]) -> tuple[object, ...]:
    return tuple(
        slot.get(key) for key in ("material_type", "material_brand", "color_hex")
    )


class TestQidiBoxExtras:
    def test_reads_what_each_slot_holds(self) -> None:
        first, second, *_ = _slots(_status(0, 1, 0, 0))

        assert first == {
            "slot_key": "qidi_box:0:1",
            "label": "Box 1 slot 1",
            "state": "loaded",
            "presence_basis": "sensor",
            "material_type": "PLA",
            "material_brand": "Sample Maker",
            "color_hex": "1F6FEB",
        }
        assert (second["state"], _material(second)) == ("empty", (None, None, None))

    @pytest.mark.parametrize(
        "switch", [None, 2, True, "0"], ids=["silent", "odd", "boolean", "textual"]
    )
    def test_a_switch_it_cannot_read_leaves_the_slot_unknown(
        self, switch: object
    ) -> None:
        slot = _slots(_status(switch, 0, 0, 0))[0]

        assert (slot["state"], slot["presence_basis"]) == ("unknown", "unknown")
        assert slot["material_type"] == "PLA"

    def test_a_box_without_switches_keeps_its_records_unproven(self) -> None:
        slots = _slots(_status())

        assert [slot["state"] for slot in slots] == ["unknown"] * 4
        assert {slot["material_type"] for slot in slots} == {"PLA"}

    @pytest.mark.parametrize("record", [{}, None, "PLA"], ids=["blank", "null", "text"])
    def test_a_slot_without_a_record_uses_the_saved_numbers(
        self, record: object
    ) -> None:
        slot = _slots(
            _status(0, 0, 0, 0, record=record, variables=_OLD_CODES), _FILAMENTS
        )[0]

        assert _material(slot) == ("PETG", "QIDI", "E8590C")

    def test_saved_numbers_mean_nothing_without_the_printers_list(self) -> None:
        slot = _slots(_status(0, 0, 0, 0, record={}, variables=_OLD_CODES))[0]

        assert (slot["state"], _material(slot)) == ("loaded", (None, None, None))

    def test_a_record_outranks_older_saved_numbers(self) -> None:
        slot = _slots(_status(0, 0, 0, 0, variables=_OLD_CODES), _FILAMENTS)[0]

        assert slot["material_type"] == "PLA"

    @pytest.mark.parametrize(
        "record",
        [
            pytest.param({"filament_type": 3, "vendor_str": "Sample"}, id="number"),
            pytest.param({"filament_type": "", "vendor_str": "Sample"}, id="blank"),
            pytest.param({"color_rgb_str": "#1F6FEB"}, id="color-not-a-list"),
            pytest.param({"color_rgb_str": ["blue"]}, id="color-name"),
        ],
    )
    def test_leaves_a_malformed_record_unnamed(self, record: object) -> None:
        slot = _slots(_status(0, 0, 0, 0, record=record))[0]

        assert (slot["state"], _material(slot)) == ("loaded", (None, None, None))

    def test_keeps_a_long_name_within_what_a_slot_stores(self) -> None:
        record = _RECORD | {"filament_type": "P" * 5000}

        slot = _slots(_status(0, 0, 0, 0, record=record))[0]

        assert slot["material_type"] == "P" * 128

    def test_numbers_the_slots_of_every_box(self) -> None:
        slots = _slots(_status(*[0] * 16, boxes=4))

        assert len(slots) == 16
        assert (slots[-1]["slot_key"], slots[-1]["label"]) == (
            "qidi_box:3:4",
            "Box 4 slot 4",
        )

    def test_a_missing_box_leaves_every_slot_unknown(self) -> None:
        slots = _slots(_status(*[0] * 8, boxes=1))

        assert [slot["state"] for slot in slots] == ["unknown"] * 8
        assert {_material(slot) for slot in slots} == {(None, None, None)}

    @pytest.mark.parametrize(
        "boxes",
        [
            pytest.param([{}] * 5, id="five"),
            pytest.param({"0": {}}, id="not-a-list"),
            pytest.param([None], id="not-an-object"),
            pytest.param(0, id="number"),
        ],
    )
    def test_refuses_an_unknown_layout(self, boxes: object) -> None:
        with pytest.raises(StationUnreadable):
            qidi_box_extras_material_slots({"box_extras": {"boxes": boxes}})

    @pytest.mark.parametrize(
        "status",
        [{}, {"box_extras": {}}, {"box_extras": {"boxes": []}}],
        ids=["absent", "off", "none"],
    )
    def test_says_nothing_while_no_box_is_listed(self, status: dict[str, Any]) -> None:
        assert qidi_box_extras_material_slots(status) is None
