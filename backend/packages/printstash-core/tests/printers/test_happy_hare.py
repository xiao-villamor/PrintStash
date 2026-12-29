"""An ``mmu`` object describes one slot per gate, whoever publishes it."""

from __future__ import annotations

from typing import Any

import pytest

from printstash_core.printers.happy_hare import happy_hare_material_slots
from printstash_core.printers.station_slots import StationUnreadable


def _mmu(**changes: Any) -> dict[str, Any]:
    return {
        "mmu": {
            "num_gates": 4,
            "gate_status": [1, 0, 2, -1],
            "gate_material": ["PLA", "PLA", "PETG", "ABS"],
            "gate_vendor": ["Sample Maker", "", "", ""],
            "gate_color": ["1f6feb", "ff0000", "2b8a3eff", ""],
            "gate_spool_id": [31, 5, -1, 0],
            "spoolman_support": "readonly",
            **changes,
        }
    }


def _slots(**changes: Any) -> list[dict[str, Any]]:
    slots = happy_hare_material_slots(_mmu(**changes))
    assert slots is not None
    return slots


class TestHappyHareSlots:
    def test_reads_each_gate(self) -> None:
        assert [
            (
                slot["slot_key"],
                slot["label"],
                slot["state"],
                slot.get("material_type"),
                slot.get("material_brand"),
                slot.get("color_hex"),
                slot.get("external_spool_id"),
            )
            for slot in _slots()
        ] == [
            (
                *("happy_hare:0:0", "Gate 0", "loaded"),
                *("PLA", "Sample Maker", "1F6FEB", 31),
            ),
            ("happy_hare:0:1", "Gate 1", "empty", None, None, None, None),
            ("happy_hare:0:2", "Gate 2", "loaded", "PETG", None, "2B8A3E", None),
            ("happy_hare:0:3", "Gate 3", "unknown", "ABS", None, None, None),
        ]

    def test_does_not_claim_a_sensor_saw_the_spool(self) -> None:
        assert {slot["presence_basis"] for slot in _slots()} == {"unknown"}

    def test_a_gate_beyond_a_short_list_is_unknown(self) -> None:
        slots = _slots(gate_status=[1], gate_material=["PLA"], gate_vendor=None)

        assert [(slot["state"], slot["material_type"]) for slot in slots] == [
            ("loaded", "PLA"),
            ("unknown", None),
            ("unknown", None),
            ("unknown", None),
        ]

    @pytest.mark.parametrize("status", [7, True, "1", None])
    def test_an_unrecognized_status_is_unknown(self, status: object) -> None:
        assert _slots(num_gates=1, gate_status=[status])[0]["state"] == "unknown"

    @pytest.mark.parametrize(
        ("rgb", "color"),
        [
            pytest.param([1.0, 0.647, 0.0], "FFA500", id="fractions"),
            pytest.param([255, 165, 0], None, id="out-of-range"),
            pytest.param([1.0, 0.5], None, id="too-short"),
            pytest.param([True, 0.5, 0.1], None, id="not-numbers"),
            pytest.param(None, None, id="missing"),
        ],
    )
    def test_resolves_a_named_color_by_its_rgb_value(
        self, rgb: object, color: str | None
    ) -> None:
        slots = _slots(num_gates=1, gate_color=["orange"], gate_color_rgb=[rgb])

        assert slots[0]["color_hex"] == color

    def test_a_color_without_a_material_is_not_reported(self) -> None:
        slot = _slots(num_gates=1, gate_material=[""], gate_color=["000000FF"])[0]

        assert slot["material_type"] is None
        assert slot.get("color_hex") is None

    @pytest.mark.parametrize("support", ["off", None, True, ["readonly"], {}])
    def test_ignores_spool_numbers_without_spoolman(self, support: object) -> None:
        slots = _slots(spoolman_support=support)

        assert {slot.get("external_spool_id") for slot in slots} == {None}

    @pytest.mark.parametrize(
        "status",
        [{}, {"mmu": {}}, {"mmu": {"num_gates": 0}}, {"mmu": {"num_gates": None}}],
        ids=["absent", "not-installed", "no-gates", "null"],
    )
    def test_a_printer_without_a_unit_reports_nothing(
        self, status: dict[str, Any]
    ) -> None:
        assert happy_hare_material_slots(status) is None

    @pytest.mark.parametrize(
        "changes",
        [
            {"num_gates": 65},
            {"num_gates": -1},
            {"num_gates": "4"},
            {"num_gates": True},
            {"gate_status": None},
        ],
        ids=["too-many", "negative", "text", "flag", "no-status"],
    )
    def test_refuses_an_object_of_another_shape(self, changes: dict[str, Any]) -> None:
        with pytest.raises(StationUnreadable):
            happy_hare_material_slots(_mmu(**changes))
