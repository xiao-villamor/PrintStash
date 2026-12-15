"""A QIDI Box report describes slot occupancy and FilaMan's spool number only."""

from typing import Any

import pytest

from printstash_core.printers.moonraker import SUBSCRIPTIONS
from printstash_core.printers.qidi_box import qidi_box_material_slots


def _status(
    inserted: tuple[object, ...] = (0, 1, 1, 1),
    *,
    online: object = 1,
    box_count: object = 1,
    variables: dict[str, object] | None = None,
) -> dict[str, Any]:
    box: dict[str, object] = {"box0_is_online": online}
    box.update(
        {f"box0_box_inserted_{index}": value for index, value in enumerate(inserted)}
    )
    return {
        "multi_color_controller": {"box_count": box_count, "box": box},
        "save_variables": {"variables": variables or {}},
    }


def _summary(slots: list[dict[str, Any]] | None) -> list[tuple[object, ...]]:
    assert slots is not None
    return [
        (slot["slot_key"], slot["label"], slot["state"], slot["external_spool_id"])
        for slot in slots
    ]


class TestQidiBoxSlots:
    def test_reports_every_slot_with_the_filaman_number_of_a_loaded_one(self) -> None:
        slots = qidi_box_material_slots(
            _status(variables={"spool_slot0": 50, "spool_slot1": 7, "spool_slot2": 9})
        )

        assert _summary(slots) == [
            ("qidi_box:0:1", "Box 1 slot 1", "empty", None),
            ("qidi_box:0:2", "Box 1 slot 2", "loaded", 7),
            ("qidi_box:0:3", "Box 1 slot 3", "loaded", 9),
            ("qidi_box:0:4", "Box 1 slot 4", "loaded", None),
        ]

    def test_an_offline_box_reports_unknown_occupancy(self) -> None:
        slots = qidi_box_material_slots(
            _status((1, 1, 0, 0), online=0, variables={"spool_slot0": 3})
        )

        assert {slot["state"] for slot in slots or []} == {"unknown"}
        assert {slot["external_spool_id"] for slot in slots or []} == {None}

    @pytest.mark.parametrize("value", [None, 2, True, "1"])
    def test_an_unrecognized_sensor_value_is_unknown(self, value: object) -> None:
        slots = qidi_box_material_slots(_status((value, 1, 0, 1)))

        assert slots is not None
        assert slots[0]["state"] == "unknown"
        assert [slot["state"] for slot in slots[1:]] == ["loaded", "empty", "loaded"]

    @pytest.mark.parametrize("number", [0, -4, True, "7", 7.0])
    def test_an_invalid_spool_number_is_not_reported(self, number: object) -> None:
        slots = qidi_box_material_slots(
            _status((1, 0, 0, 0), variables={"spool_slot0": number})
        )

        assert slots is not None
        assert slots[0]["state"] == "loaded"
        assert slots[0]["external_spool_id"] is None

    def test_missing_saved_variables_leave_occupancy_intact(self) -> None:
        status = _status((1, 0, 0, 0))
        del status["save_variables"]

        assert _summary(qidi_box_material_slots(status))[0] == (
            "qidi_box:0:1",
            "Box 1 slot 1",
            "loaded",
            None,
        )

    @pytest.mark.parametrize(
        "controller",
        [
            pytest.param({"box_count": 2, "box": {"box0_is_online": 1}}, id="two"),
            pytest.param({"box_count": 0}, id="none"),
            pytest.param({"box_count": 1, "box": "offline"}, id="malformed"),
        ],
    )
    def test_an_unsupported_layout_claims_no_slots(
        self, controller: dict[str, object]
    ) -> None:
        assert qidi_box_material_slots({"multi_color_controller": controller}) == []

    @pytest.mark.parametrize(
        "status",
        [
            pytest.param({}, id="absent"),
            pytest.param({"multi_color_controller": {}}, id="empty"),
            pytest.param({"save_variables": {"variables": {}}}, id="filaman-only"),
        ],
    )
    def test_a_printer_without_a_box_controller_reports_nothing(
        self, status: dict[str, object]
    ) -> None:
        assert qidi_box_material_slots(status) is None

    def test_moonraker_subscribes_to_the_box_objects(self) -> None:
        assert SUBSCRIPTIONS["multi_color_controller"] is None
        assert SUBSCRIPTIONS["save_variables"] == ["variables"]
