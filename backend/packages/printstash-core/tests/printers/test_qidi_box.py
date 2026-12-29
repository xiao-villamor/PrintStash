"""A QIDI Box report says what each slot holds and how sure that is."""

from typing import Any

import pytest

from printstash_core.printers.qidi_box import (
    QidiFilaments,
    parse_qidi_filaments,
    qidi_box_material_slots,
)
from printstash_core.printers.station_slots import StationUnreadable

_FILAMENTS = QidiFilaments(
    materials={3: "PLA", 8: "PETG"},
    vendors={0: "Generic", 1: "QIDI"},
    colors={2: "#1F6FEB"},
)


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
            pytest.param({"box_count": 5, "box": {"box0_is_online": 1}}, id="five"),
            pytest.param({"box_count": -1, "box": {}}, id="negative"),
            pytest.param({"box_count": "1", "box": {}}, id="textual-count"),
            pytest.param({"box": {"box0_is_online": 1}}, id="no-count"),
            pytest.param({"box_count": 1, "box": "offline"}, id="malformed"),
        ],
    )
    def test_refuses_an_unsupported_layout(self, controller: dict[str, object]) -> None:
        with pytest.raises(StationUnreadable):
            qidi_box_material_slots({"multi_color_controller": controller})

    def test_a_controller_without_boxes_has_no_slots(self) -> None:
        assert (
            qidi_box_material_slots({"multi_color_controller": {"box_count": 0}}) == []
        )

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

    def test_reads_every_connected_box(self) -> None:
        box = {
            "box0_is_online": 1,
            "box1_is_online": 1,
            "box0_box_inserted_0": 1,
            "box1_box_inserted_3": 1,
        }
        slots = qidi_box_material_slots(
            {
                "multi_color_controller": {"box_count": 2, "box": box},
                "save_variables": {
                    "variables": {"filament_slot7": 8, "spool_slot7": 40}
                },
            },
            _FILAMENTS,
        )

        assert slots is not None
        assert [slot["slot_key"] for slot in slots if slot["state"] == "loaded"] == [
            "qidi_box:0:1",
            "qidi_box:1:4",
        ]
        assert slots[7]["material_type"] == "PETG"
        assert slots[7]["external_spool_id"] is None


class TestQidiBoxPresence:
    @pytest.mark.parametrize(
        ("inserted", "runout", "state", "basis"),
        [
            pytest.param(1, 0, "loaded", "sensor", id="both-loaded"),
            pytest.param(0, 1, "empty", "sensor", id="both-empty"),
            pytest.param(1, 1, "unknown", "unknown", id="only-the-flag"),
            pytest.param(0, 0, "unknown", "unknown", id="only-the-switch"),
            pytest.param(1, None, "loaded", "sensor", id="no-switch"),
            pytest.param(1, "0", "unknown", "unknown", id="odd-switch"),
        ],
    )
    def test_needs_both_signals_to_agree(
        self, inserted: int, runout: object, state: str, basis: str
    ) -> None:
        status = _status((inserted, 0, 0, 0))
        status["box_stepper slot0"] = {"runout_button": runout}

        slots = qidi_box_material_slots(status)

        assert slots is not None
        assert (slots[0]["state"], slots[0]["presence_basis"]) == (state, basis)


class TestQidiBoxMaterial:
    def test_explains_saved_numbers_with_the_printers_list(self) -> None:
        slots = qidi_box_material_slots(
            _status(
                (1, 0, 0, 0),
                variables={"filament_slot0": 3, "color_slot0": 2, "vendor_slot0": 1},
            ),
            _FILAMENTS,
        )

        assert slots is not None
        assert (
            slots[0]["material_type"],
            slots[0]["material_brand"],
            slots[0]["color_hex"],
        ) == ("PLA", "QIDI", "1F6FEB")

    @pytest.mark.parametrize(
        ("filaments", "variables"),
        [
            pytest.param(
                None,
                {"filament_slot0": 3, "color_slot0": 2, "vendor_slot0": 1},
                id="no-list",
            ),
            pytest.param(
                _FILAMENTS,
                {"filament_slot0": 99, "color_slot0": 99, "vendor_slot0": 1},
                id="unlisted",
            ),
            pytest.param(
                _FILAMENTS,
                {"filament_slot0": True, "color_slot0": True, "vendor_slot0": True},
                id="not-numbers",
            ),
            pytest.param(_FILAMENTS, {}, id="nothing-saved"),
        ],
    )
    def test_leaves_what_it_cannot_explain_unknown(
        self, filaments: QidiFilaments | None, variables: dict[str, object]
    ) -> None:
        slots = qidi_box_material_slots(
            _status((1, 0, 0, 0), variables=variables), filaments
        )

        assert slots is not None
        assert slots[0]["state"] == "loaded"
        assert (
            slots[0]["material_type"],
            slots[0]["material_brand"],
            slots[0]["color_hex"],
        ) == (None, None, None)

    def test_reads_the_names_newer_firmware_spells_out(self) -> None:
        status = _status(
            (1, 0, 0, 0),
            variables={"filament_slot0": "material-id", "color_slot0": ["e8590cff"]},
        )
        status["multi_color_controller"]["box"] |= {
            "box0_filament_info_0_filament_type": "PETG-CF",
            "box0_filament_info_0_vendor_str": "Sample Maker",
        }

        slots = qidi_box_material_slots(status)

        assert slots is not None
        assert (
            slots[0]["material_type"],
            slots[0]["material_brand"],
            slots[0]["color_hex"],
        ) == ("PETG-CF", "Sample Maker", "E8590C")

    @pytest.mark.parametrize("online", [0, 1], ids=["offline-box", "empty-slot"])
    def test_a_slot_without_a_spool_names_no_material(self, online: int) -> None:
        slots = qidi_box_material_slots(
            _status((0, 0, 0, 0), online=online, variables={"filament_slot0": 3}),
            _FILAMENTS,
        )

        assert slots is not None
        assert slots[0].get("material_type") is None

    def test_a_doubtful_slot_keeps_the_material_a_person_chose(self) -> None:
        status = _status((1, 0, 0, 0), variables={"filament_slot0": 3})
        status["box_stepper slot0"] = {"runout_button": 1}

        slots = qidi_box_material_slots(status, _FILAMENTS)

        assert slots is not None
        assert (slots[0]["state"], slots[0]["material_type"]) == ("unknown", "PLA")


class TestQidiExternalSpool:
    def test_shows_a_named_external_spool_as_declared(self) -> None:
        status = _status((0, 0, 0, 0))
        status["multi_color_controller"]["extra"] = {
            "filament_info": {
                "filament_type": "TPU",
                "vendor_str": "Sample Maker",
                "color_rgb_str": ["2B8A3E", "FFFFFF"],
            }
        }

        slots = qidi_box_material_slots(status)

        assert slots is not None
        assert slots[-1] == {
            "slot_key": "qidi_box:external",
            "label": "External spool",
            "state": "unknown",
            "presence_basis": "declared",
            "material_type": "TPU",
            "material_brand": "Sample Maker",
            "color_hex": "2B8A3E",
        }

    @pytest.mark.parametrize(
        "extra",
        [None, {}, {"filament_info": None}, {"filament_info": {"filament_type": ""}}],
        ids=["absent", "empty", "null", "unnamed"],
    )
    def test_leaves_out_an_external_spool_nobody_named(self, extra: object) -> None:
        status = _status((0, 0, 0, 0))
        status["multi_color_controller"]["extra"] = extra

        slots = qidi_box_material_slots(status)

        assert slots is not None
        assert len(slots) == 4


class TestParseQidiFilaments:
    def test_reads_types_brands_with_colors(self) -> None:
        filaments = parse_qidi_filaments(
            "[fila3]\nfilament = PLA Sample\ntype = PLA\n"
            "[fila4]\nfilament = Untyped\n[other]\ntype = PETG\n"
            "[colordict]\n2 = #1F6FEB\nname = x\n[vendor_list]\n1 = QIDI\n"
        )

        assert filaments == QidiFilaments({3: "PLA"}, {1: "QIDI"}, {2: "#1F6FEB"})

    def test_leaves_out_an_impossible_number(self) -> None:
        digits = "9" * 5000
        filaments = parse_qidi_filaments(
            f"[fila{digits}]\ntype = PLA\n[fila3]\ntype = PETG\n"
            f"[vendor_list]\n{digits} = Sample\n1 = QIDI\n"
        )

        assert filaments == QidiFilaments({3: "PETG"}, {1: "QIDI"}, {})

    def test_refuses_text_that_is_no_list(self) -> None:
        assert parse_qidi_filaments("<html>not found</html>") is None
