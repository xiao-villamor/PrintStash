"""A CFS report shows what each slot holds without identifying the owner's hardware."""

import json
from typing import Any

import pytest

from printstash_core.printers.creality_cfs import (
    CREALITY_CFS_OBJECTS,
    creality_cfs_material_slots,
    creality_cfs_report,
)

TAG = "SYNTHETICTAG0000000000000000000000000001"
SERIAL = "SYNTHETIC-SERIAL"


def _unit(**over: Any) -> dict[str, Any]:
    return {
        "state": "connect",
        "filament": "D",
        "temperature": "28",
        "measuring_wheel": -3544.03,
        "sn": SERIAL,
        "uuid": [19, 103],
        "vender": [TAG, "unknown", "none", TAG],
        "remain_len": ["0", "100", "100", "100"],
        "color_value": ["0000000", "0ffffff", "09ea7ae", "0ff37af"],
        "material_type": ["000001", "000001", "000001", "101001"],
        **over,
    }


def _placeholder() -> dict[str, Any]:
    absent = ["-1"] * 4
    return _unit(
        state="None",
        sn="-1",
        uuid="None",
        vender=absent,
        remain_len=absent,
        color_value=absent,
        material_type=absent,
    )


def _box(**over: Any) -> dict[str, Any]:
    return {
        "same_material": [
            ["000001", "0000000", ["T1A"], "PLA"],
            ["101001", "0ff37af", ["T1D"], "PETG"],
        ],
        "T1": _unit(),
        "T2": _placeholder(),
        "T3": _placeholder(),
        "T4": _placeholder(),
        **over,
    }


def _slots(box: object) -> list[dict[str, Any]] | None:
    report = creality_cfs_report(box)
    return creality_cfs_material_slots({"box": report} if report else {})


def _summary(box: object) -> list[tuple[object, ...]]:
    slots = _slots(box)
    assert slots is not None
    return [
        (slot["slot_key"], slot["state"], slot["material_type"], slot["color_hex"])
        for slot in slots
    ]


class TestCrealityCfsSlots:
    def test_reports_material_with_color_for_the_loaded_slots(self) -> None:
        assert _summary(_box()) == [
            ("creality_cfs:1:A", "loaded", "PLA", "000000"),
            ("creality_cfs:1:B", "loaded", "PLA", "FFFFFF"),
            ("creality_cfs:1:C", "unknown", None, None),
            ("creality_cfs:1:D", "loaded", "PETG", "FF37AF"),
        ]

    def test_labels_a_slot_by_its_unit_number(self) -> None:
        slots = _slots(_box())

        assert slots is not None
        assert slots[1]["label"] == "CFS 1 slot B"

    @pytest.mark.parametrize("vender", ["none", "None", "-1", "", " ", None, 0])
    def test_a_slot_without_occupancy_evidence_hides_leftover_material(
        self, vender: object
    ) -> None:
        box = _box(T1=_unit(vender=[vender, TAG, TAG, TAG]))

        assert _summary(box)[0] == ("creality_cfs:1:A", "unknown", None, None)

    @pytest.mark.parametrize("vender", [["unknown"], None, "None"])
    def test_an_incomplete_occupancy_report_leaves_the_rest_unknown(
        self, vender: object
    ) -> None:
        states = [row[1] for row in _summary(_box(T1=_unit(vender=vender)))]

        assert states[1:] == ["unknown"] * 3

    def test_the_print_job_map_does_not_move_a_slot(self) -> None:
        remapped = _box(map={"T1A": "T1A", "T1B": "T1D", "T1C": "T1B", "T1D": "T1D"})

        assert _summary(remapped) == _summary(_box())

    def test_a_second_unit_keeps_its_own_identity(self) -> None:
        keys = [row[0] for row in _summary(_box(T3=_unit()))]

        assert keys == [f"creality_cfs:{n}:{p}" for n in (1, 3) for p in "ABCD"]

    def test_unit_order_in_the_report_does_not_change_identity(self) -> None:
        box = _box(T2=_unit(vender=[TAG] * 4))
        reordered = dict(reversed(box.items()))

        assert _summary(reordered) == _summary(box)

    @pytest.mark.parametrize("state", ["None", "disconnect", None])
    def test_a_disconnected_unit_claims_no_slots(self, state: object) -> None:
        assert _slots(_box(T1=_unit(state=state))) == []

    @pytest.mark.parametrize(
        "groups",
        [
            pytest.param([], id="none"),
            pytest.param([["999999", "0000000", ["T1A"], "PLA"]], id="other-code"),
            pytest.param([["000001", "0000000"], "PLA", None], id="malformed"),
            pytest.param([["000001", "0000000", ["T1A"], "None"]], id="unnamed"),
        ],
    )
    def test_an_unnamed_material_is_left_blank(self, groups: list[object]) -> None:
        assert _summary(_box(same_material=groups))[0] == (
            "creality_cfs:1:A",
            "loaded",
            None,
            "000000",
        )

    @pytest.mark.parametrize("color", ["-1", "None", "FFFFFF", "0GGGGGG", 0, None])
    def test_an_unrecognized_color_is_left_blank(self, color: object) -> None:
        box = _box(T1=_unit(color_value=[color] * 4))

        assert _summary(box)[0] == ("creality_cfs:1:A", "loaded", "PLA", None)

    @pytest.mark.parametrize(
        "box",
        [
            pytest.param(None, id="absent"),
            pytest.param("None", id="malformed"),
            pytest.param({"slots": [], "api_version": 1}, id="community-firmware"),
            pytest.param(
                {"same_material": None, "T1": None, "T2": None, "T3": None},
                id="klipper-without-a-cfs",
            ),
        ],
    )
    def test_a_printer_without_a_cfs_reports_nothing(self, box: object) -> None:
        assert _slots(box) is None


class TestCrealityCfsReport:
    def test_names_a_material_without_what_a_database_refuses(self) -> None:
        report = creality_cfs_report(
            {"same_material": [["000001", "0000000", ["T1A"], "PL\0A"]]}
        )

        assert report["materials"] == {"000001": "PLA"}

    @pytest.mark.parametrize("private", [TAG, SERIAL, "103", "3544"])
    def test_keeps_no_hardware_identity(self, private: str) -> None:
        assert private not in json.dumps(creality_cfs_report(_box()))

    def test_a_partial_frame_reports_only_what_changed(self) -> None:
        assert set(creality_cfs_report({"T1": _unit()})) == {"T1"}

    def test_requests_only_the_fields_it_reads(self) -> None:
        assert CREALITY_CFS_OBJECTS == {
            "box": ["same_material", "T1", "T2", "T3", "T4"]
        }
