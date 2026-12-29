"""An Elegoo Centauri names the step of its print, by numbers its maker published.

A number Elegoo's own sources disagree about, or do not explain, names no step.
"""

from __future__ import annotations

from typing import Any

import pytest

from printstash_core.printers.elegoo_stage import stage_of
from printstash_core.printers.print_stage import PrintStage


def carbon(status: int) -> dict[str, Any]:
    return {"PrintInfo": {"Status": status}}


def carbon_2(sub_status: object) -> dict[str, Any]:
    return {"_cc2": {"sub_status": sub_status}}


class TestCarbon2Stage:
    @pytest.mark.parametrize(
        ("sub_status", "stage"),
        [
            pytest.param(1045, PrintStage.HOTEND_HEATING, id="nozzle"),
            pytest.param(1096, PrintStage.HOTEND_HEATING, id="nozzle-again"),
            pytest.param(1405, PrintStage.BED_HEATING, id="bed"),
            pytest.param(1906, PrintStage.BED_HEATING, id="bed-again"),
            pytest.param(2801, PrintStage.HOMING, id="homing"),
            pytest.param(2802, PrintStage.HOMING, id="homed"),
            pytest.param(2901, PrintStage.BED_LEVELING, id="levelling"),
            pytest.param(2902, PrintStage.BED_LEVELING, id="levelled"),
            pytest.param(1081, PrintStage.PREPARING, id="receiving-the-file"),
            pytest.param(1133, PrintStage.FILAMENT_LOADING, id="loading"),
            pytest.param(1144, PrintStage.FILAMENT_UNLOADING, id="unloading"),
            pytest.param(2075, None, id="printing"),
            pytest.param(2502, None, id="paused-says-no-reason"),
            pytest.param(1061, None, id="undocumented"),
            pytest.param(None, None, id="absent"),
            pytest.param([1045], None, id="malformed"),
        ],
    )
    def test_names_the_step(self, sub_status, stage):
        assert stage_of("printing", carbon_2(sub_status)) is stage

    @pytest.mark.parametrize("state", ["standby", "busy", "complete", "error"])
    def test_names_no_step_outside_a_print(self, state):
        assert stage_of(state, carbon_2(2901)) is None


class TestCarbonStage:
    @pytest.mark.parametrize(
        ("status", "stage"),
        [
            pytest.param(1, PrintStage.HOMING, id="homing"),
            pytest.param(10, PrintStage.PREPARING, id="checking-the-file"),
            pytest.param(15, PrintStage.BED_LEVELING, id="levelling"),
            pytest.param(16, PrintStage.HEATING, id="heating"),
            pytest.param(17, PrintStage.VIBRATION_CALIBRATION, id="resonance"),
            pytest.param(20, PrintStage.PREPARING, id="between-steps"),
            pytest.param(13, None, id="printing"),
            pytest.param(25, None, id="sources-disagree"),
        ],
    )
    def test_names_the_step(self, status, stage):
        assert stage_of("printing", carbon(status)) is stage

    def test_names_no_step_once_it_is_idle(self):
        assert stage_of("standby", carbon(15)) is None

    @pytest.mark.parametrize("raw", [{}, {"PrintInfo": None}, {"_cc2": None}])
    def test_survives_a_status_without_a_print(self, raw):
        assert stage_of("printing", raw) is None
