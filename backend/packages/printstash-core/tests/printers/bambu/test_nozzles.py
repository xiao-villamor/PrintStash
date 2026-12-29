"""A Bambu printer with two nozzles says how warm each of them is.

Its older fields describe the nozzle in use only. A second list has one entry
for each nozzle, and one number of it packs the reading and the target. The
reports use the shape every other printer with several tools already has. All
values are invented, and nothing here was tried on a printer.
"""

import pytest

from printstash_core.printers import PrinterSnapshot
from printstash_core.printers.bambu_nozzles import NozzleSide

from .conftest import make_client

RIGHT = "temperature_sensor nozzle T0"
LEFT = "temperature_sensor nozzle T1"


def packed(reading, target=0):
    return target << 16 | reading


def nozzles(*entries, state=0x02):
    return {"device": {"extruder": {"info": list(entries), "state": state}}}


def complete(report):
    return {"command": "push_status", "msg": 0, "gcode_state": "IDLE", **report}


def read(*reports):
    client = make_client()
    return [client._normalize_status({"print": report}) for report in reports]


WARM_RIGHT = {"id": 0, "temp": packed(38)}
HOT_LEFT = {"id": 1, "temp": packed(218, 220)}


class TestNozzleReader:
    def test_reads_the_temperature_with_the_target_of_each_nozzle(self):
        status = read(complete(nozzles(WARM_RIGHT, HOT_LEFT)))[0]

        assert (status[RIGHT], status[LEFT]) == (
            {"side": NozzleSide.RIGHT, "temperature": 38, "target": 0},
            {"side": NozzleSide.LEFT, "temperature": 218, "target": 220},
        )

    @pytest.mark.parametrize(
        ("state", "active"),
        [
            (0x002, "extruder"),
            (0x112, "extruder1"),
            (0x1F2, None),
            (0x052, None),
        ],
        ids=["right", "left", "changing", "not one of the two"],
    )
    def test_names_the_nozzle_in_use_only_when_reported(self, state, active):
        status = read(complete(nozzles(WARM_RIGHT, HOT_LEFT, state=state)))[0]

        assert status["toolhead"] == {"extruder": active}

    def test_does_not_name_the_nozzle_in_use_without_its_field(self):
        report = {"device": {"extruder": {"info": [WARM_RIGHT, HOT_LEFT]}}}

        assert read(complete(report))[0]["toolhead"] == {"extruder": None}

    @pytest.mark.parametrize(
        "right",
        [{"id": 0}, {"id": 0, "temp": "hot"}, {"id": 0, "temp": -1}, "broken"],
        ids=["no field", "not a number", "negative", "malformed entry"],
    )
    def test_a_missing_reading_stays_unknown(self, right):
        status = read(complete(nozzles(right, HOT_LEFT)))[0]

        assert (status[RIGHT], status[LEFT]["temperature"]) == (
            {"side": NozzleSide.RIGHT, "temperature": None, "target": None},
            218,
        )

    def test_a_nozzle_left_out_of_a_complete_report_is_unknown(self):
        status = read(complete(nozzles(HOT_LEFT)))[0]

        assert status[RIGHT]["temperature"] is None

    @pytest.mark.parametrize(
        "report",
        [{}, {"device": {}}, {"device": {"extruder": "broken"}}],
        ids=["no device", "no nozzles", "malformed"],
    )
    def test_both_are_unknown_after_a_complete_report_without_them(self, report):
        first = complete(nozzles(WARM_RIGHT, HOT_LEFT))

        status = read(first, complete(report))[1]

        assert (status[RIGHT], status[LEFT], status["toolhead"]) == (
            {"side": NozzleSide.RIGHT, "temperature": None, "target": None},
            {"side": NozzleSide.LEFT, "temperature": None, "target": None},
            {"extruder": None},
        )

    def test_an_impossible_reading_is_unknown(self):
        status = read(complete(nozzles(WARM_RIGHT, {"id": 1, "temp": 0xFFFFFFFF})))[0]

        assert (status[LEFT]["temperature"], status[LEFT]["target"]) == (None, None)

    def test_a_partial_report_speaks_only_of_the_nozzle_it_names(self):
        partial = {"device": {"extruder": {"info": [{"id": 1, "temp": packed(190)}]}}}

        status = read(complete(nozzles(WARM_RIGHT, HOT_LEFT)), partial)[1]

        assert status == {
            LEFT: {"side": NozzleSide.LEFT, "temperature": 190, "target": 0}
        }

    def test_a_change_of_nozzle_can_arrive_alone(self):
        change = {"device": {"extruder": {"state": 0x112}}}

        status = read(complete(nozzles(WARM_RIGHT, HOT_LEFT)), change)[1]

        assert status == {"toolhead": {"extruder": "extruder1"}}

    @pytest.mark.parametrize(
        "report",
        [
            {"nozzle_temper": 218, "nozzle_target_temper": 220},
            nozzles({"id": 0, "temp": packed(218, 220)}, state=0x01),
            {"device": {"extruder": "broken"}},
            {"device": None},
        ],
        ids=["older fields", "one nozzle", "malformed", "no device"],
    )
    def test_one_nozzle_keeps_the_report_it_had(self, report):
        status = read(complete(report))[0]

        assert [key for key in status if key == "toolhead" or "nozzle T" in key] == []

    def test_the_hotend_reading_stays_the_nozzle_in_use(self):
        report = nozzles(WARM_RIGHT, HOT_LEFT, state=0x112)

        status = read(complete({**report, "nozzle_temper": 218}))[0]

        assert status["extruder"] == {"temperature": 218}

    def test_the_snapshot_carries_both_nozzles(self):
        report = complete(nozzles(WARM_RIGHT, HOT_LEFT, state=0x112))

        snapshot = PrinterSnapshot.from_legacy_payload(read(report)[0])

        assert (
            snapshot.temperatures[RIGHT].temperature,
            snapshot.temperatures[LEFT].target,
            snapshot.active_extruder,
        ) == (38, 220, "extruder1")
