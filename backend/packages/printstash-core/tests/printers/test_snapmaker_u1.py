"""A Snapmaker U1 reports one slot per toolhead with the evidence behind it."""

from __future__ import annotations

from typing import Any

import pytest

from printstash_core.printers.snapmaker_u1 import snapmaker_u1_material_slots
from printstash_core.printers.station_slots import StationUnreadable


def _u1(**changes: Any) -> dict[str, Any]:
    return {
        "print_task_config": {
            "filament_exist": [True, False, True, True],
            "filament_type": ["PLA", "PLA", "PETG", "NONE"],
            "filament_vendor": ["Snapmaker", "Snapmaker", "NONE", "NONE"],
            "filament_color_rgba": ["1F6FEBFF", "FF0000FF", "bad", "FFFFFFFF"],
            "filament_official": [True, True, False, False],
            **changes,
        }
    }


def _slots(status: dict[str, Any]) -> list[dict[str, Any]]:
    slots = snapmaker_u1_material_slots(status)
    assert slots is not None
    return slots


class TestSnapmakerU1Slots:
    def test_reads_each_toolhead(self) -> None:
        assert [
            (
                slot["slot_key"],
                slot["label"],
                slot["state"],
                slot.get("material_type"),
                slot.get("material_brand"),
                slot.get("color_hex"),
            )
            for slot in _slots(_u1())
        ] == [
            (
                *("snapmaker_u1:0:1", "Toolhead 1", "loaded"),
                *("PLA", "Snapmaker", "1F6FEB"),
            ),
            ("snapmaker_u1:0:2", "Toolhead 2", "empty", None, None, None),
            ("snapmaker_u1:0:3", "Toolhead 3", "loaded", "PETG", None, None),
            ("snapmaker_u1:0:4", "Toolhead 4", "loaded", None, None, None),
        ]

    @pytest.mark.parametrize(
        ("sensors", "official", "basis"),
        [
            pytest.param({}, False, "declared", id="nothing"),
            pytest.param({}, True, "tag", id="official-tag"),
            pytest.param(
                {
                    "filament_feed left": {
                        "extruder0": {"module_exist": True, "filament_detected": True}
                    }
                },
                True,
                "sensor",
                id="feeder",
            ),
            pytest.param(
                {
                    "filament_feed left": {
                        "extruder0": {"module_exist": False, "filament_detected": True}
                    }
                },
                False,
                "declared",
                id="feeder-not-fitted",
            ),
            pytest.param(
                {
                    "filament_motion_sensor e0_filament": {
                        "enabled": True,
                        "filament_detected": True,
                    }
                },
                False,
                "sensor",
                id="toolhead-sensor",
            ),
            pytest.param(
                {
                    "filament_motion_sensor e0_filament": {
                        "enabled": False,
                        "filament_detected": True,
                    }
                },
                False,
                "declared",
                id="sensor-turned-off",
            ),
        ],
    )
    def test_says_what_makes_a_toolhead_loaded(
        self, sensors: dict[str, Any], official: bool, basis: str
    ) -> None:
        status = {**_u1(filament_exist=[True], filament_official=[official]), **sensors}

        assert _slots(status)[0]["presence_basis"] == basis

    @pytest.mark.parametrize(
        ("number", "expected"), [(21, 21), (0, None), (-1, None), ("21", None)]
    )
    def test_reports_only_a_real_spool_number(
        self, number: object, expected: int | None
    ) -> None:
        slots = _slots(_u1(filament_spool_id=[number]))

        assert slots[0]["external_spool_id"] == expected

    def test_an_unrecognized_presence_is_unknown(self) -> None:
        slot = _slots(_u1(filament_exist=[None]))[0]

        assert (slot["state"], slot["presence_basis"]) == ("unknown", "unknown")
        assert slot["material_type"] == "PLA"

    @pytest.mark.parametrize(
        "status",
        [{}, {"print_task_config": None}, {"print_task_config": {"other": 1}}],
        ids=["absent", "null", "another-object"],
    )
    def test_another_printer_reports_nothing(self, status: dict[str, Any]) -> None:
        assert snapmaker_u1_material_slots(status) is None

    @pytest.mark.parametrize(
        "present", [[], "yes", [True] * 65], ids=["empty", "text", "too-many"]
    )
    def test_refuses_an_object_of_another_shape(self, present: object) -> None:
        with pytest.raises(StationUnreadable):
            snapmaker_u1_material_slots(_u1(filament_exist=present))
