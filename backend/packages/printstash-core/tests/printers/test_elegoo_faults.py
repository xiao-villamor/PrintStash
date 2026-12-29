"""An Elegoo Centauri says in words why it stopped.

The meanings are Elegoo's own: the error page of the Carbon 2 on its wiki, and the
SDCP document for the Carbon. A code none of them explains
must still reach the person as a number. The one code that must stay quiet is 1211,
which a Carbon 2 also raises while it swaps colours in a healthy print.
"""

from __future__ import annotations

from typing import Any

import pytest

from printstash_core.printers.elegoo_faults import (
    fault_code,
    faults_of,
    stopping_fault,
)
from printstash_core.printers.faults import (
    MOST_FAULTS,
    FaultCause,
    FaultSeverity,
    MaintenanceTask,
)

PAUSED, PAUSED_FOR_A_SWAP, PRINTING, PAUSING = 2502, 2505, 2075, 2501


def carbon(status: int, error: object) -> dict[str, Any]:
    return {"PrintInfo": {"Status": status, "ErrorNumber": error}}


def carbon_2(*codes: object, sub_status: object = PAUSED) -> dict[str, Any]:
    return {"_cc2": {"sub_status": sub_status, "exception_status": list(codes)}}


def causes(state: str, raw: dict[str, Any]) -> list[tuple[object, object]]:
    return [(fault["code"], fault["cause"]) for fault in faults_of(state, raw).active]


class TestCarbon2Faults:
    @pytest.mark.parametrize(
        ("code", "cause"),
        [
            pytest.param(101, FaultCause.BED_NOT_HEATING, id="bed"),
            pytest.param(104, FaultCause.NOZZLE_TEMPERATURE_SENSOR, id="sensor"),
            pytest.param(707, FaultCause.TOOLHEAD_COVER_OFF, id="cover"),
            pytest.param(1211, FaultCause.FILAMENT_RUNOUT, id="runout"),
            pytest.param(1251, FaultCause.FILAMENT_STATION_JAM, id="canvas"),
            pytest.param(1264, FaultCause.FILAMENT_NOT_EXTRUDING, id="clog"),
            pytest.param(1299, None, id="unpublished"),
        ],
    )
    def test_names_a_published_code(self, code, cause):
        assert causes("paused", carbon_2(code)) == [(str(code), cause)]

    def test_a_worn_filter_is_upkeep(self):
        read = faults_of("printing", carbon_2(109, sub_status=PRINTING))

        assert read.active == ()
        assert read.maintenance == (
            {"code": "109", "task": MaintenanceTask.REPLACE_AIR_FILTER},
        )

    @pytest.mark.parametrize("state", ["paused", "error"])
    def test_an_empty_sensor_makes_109_a_runout(self, state):
        raw = carbon_2(109)
        raw["_cc2"]["filament_detected"] = 0

        read = faults_of(state, raw)

        assert causes(state, raw) == [("109", FaultCause.FILAMENT_RUNOUT)]
        assert read.maintenance == ()
        assert stopping_fault(read.stop_code(state), carbon_2=True) == (
            "109",
            FaultCause.FILAMENT_RUNOUT,
        )

    @pytest.mark.parametrize(
        ("state", "codes", "sub_status", "detected"),
        [
            pytest.param("paused", (109,), PAUSED, 1, id="filament-is-there"),
            pytest.param("standby", (109,), 0, 0, id="idle-and-unloaded"),
            pytest.param("paused", (109,), PAUSED_FOR_A_SWAP, 0, id="colour-swap"),
            pytest.param("paused", (109, 1211), PAUSED, 0, id="canvas-says-runout"),
        ],
    )
    def test_109_stays_upkeep(self, state, codes, sub_status, detected):
        raw = carbon_2(*codes, sub_status=sub_status)
        raw["_cc2"]["filament_detected"] = detected

        assert [item["code"] for item in faults_of(state, raw).maintenance] == ["109"]

    @pytest.mark.parametrize(
        ("state", "sub_status"),
        [
            pytest.param("printing", PRINTING, id="while-printing"),
            pytest.param("paused", PAUSED_FOR_A_SWAP, id="paused-for-the-swap"),
            pytest.param("paused", 1144, id="unloading"),
            pytest.param("busy", 1133, id="from-the-menu"),
        ],
    )
    def test_a_colour_swap_is_not_a_runout(self, state, sub_status):
        assert causes(state, carbon_2(1211, sub_status=sub_status)) == []

    @pytest.mark.parametrize(
        ("state", "sub_status"),
        [("paused", PAUSED), ("paused", PAUSING), ("error", 0), ("standby", 0)],
    )
    def test_a_printer_that_stopped_ran_out(self, state, sub_status):
        assert causes(state, carbon_2(1211, sub_status=sub_status)) == [
            ("1211", FaultCause.FILAMENT_RUNOUT)
        ]

    def test_reads_each_code_once_within_bounds(self):
        codes = [705, 705, 0, -1, True, "705", None, 100_000, *range(3000, 3040)]

        read = [code for code, _ in causes("paused", carbon_2(*codes))]

        assert read[:2] == ["705", "3000"]
        assert len(read) == MOST_FAULTS

    @pytest.mark.parametrize("listed", [None, 705, {"code": 705}, "705"])
    def test_survives_codes_that_are_not_a_list(self, listed):
        raw = {"_cc2": {"sub_status": PAUSED, "exception_status": listed}}

        assert causes("paused", raw) == []


class TestCarbonFaults:
    @pytest.mark.parametrize(
        ("number", "cause"),
        [
            pytest.param(1, FaultCause.FILE_DAMAGED, id="checksum"),
            pytest.param(2, FaultCause.FILE_DAMAGED, id="unreadable"),
            pytest.param(3, FaultCause.FILE_FOR_ANOTHER_PRINTER, id="resolution"),
            pytest.param(5, FaultCause.FILE_FOR_ANOTHER_PRINTER, id="model"),
            pytest.param(101, None, id="carbon-2-meaning-does-not-apply"),
        ],
    )
    def test_names_a_documented_error(self, number, cause):
        assert causes("error", carbon(14, number)) == [(str(number), cause)]

    @pytest.mark.parametrize("state", ["standby", "printing", "complete"])
    def test_an_old_error_is_not_a_fault_of_now(self, state):
        assert causes(state, carbon(0, 1)) == []

    @pytest.mark.parametrize("error", [0, None, "1", True])
    def test_no_number_is_no_fault(self, error):
        assert causes("error", carbon(14, error)) == []


class TestStopCode:
    def test_is_the_named_fault_when_the_print_stopped(self):
        raw = carbon_2(2002, 1299, 1243)

        assert faults_of("paused", raw).stop_code("paused") == "1243"

    def test_is_the_unnamed_fault_when_nothing_explains_it(self):
        assert faults_of("error", carbon_2(1299)).stop_code("error") == "1299"

    def test_a_cloud_out_of_reach_stops_no_print(self):
        read = faults_of("paused", carbon_2(2002))

        assert read.active[0]["severity"] == FaultSeverity.NOTICE
        assert read.stop_code("paused") is None

    def test_a_running_print_has_not_stopped(self):
        raw = carbon_2(705, sub_status=PRINTING)

        assert faults_of("printing", raw).stop_code("printing") is None


class TestStoppingFault:
    def test_explains_a_code_by_its_model(self):
        assert stopping_fault("101", carbon_2=True) == (
            "101",
            FaultCause.BED_NOT_HEATING,
        )
        assert stopping_fault("101", carbon_2=False) == ("101", None)
        assert stopping_fault("1", carbon_2=False) == ("1", FaultCause.FILE_DAMAGED)

    @pytest.mark.parametrize("message", ["", "Printing", None, 101, "0", "0101"])
    def test_other_text_is_no_code(self, message):
        assert stopping_fault(message, carbon_2=True) is None


class TestFaultCode:
    @pytest.mark.parametrize("value", ["1", "109", "1211", "99999"])
    def test_reads_a_code_again(self, value):
        assert fault_code(value) == value

    @pytest.mark.parametrize("value", ["", "0", "100000", "12a", "1211\n", "١٢", 1211])
    def test_refuses_anything_else(self, value):
        assert fault_code(value) is None
