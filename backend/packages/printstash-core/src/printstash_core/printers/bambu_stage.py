"""Read the stage of a Bambu print from reports that carry only what changed."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from .models import telemetry_counter
from .print_stage import PAUSED_STAGES, PrintStage

_PROGRESS = ("mc_percent", "layer_num", "total_layer_num", "mc_print_sub_stage")
_ACTIVE = frozenset({"prepare", "slicing", "running", "pause"})
_UNLOADING = 22
_ENDING_STEP = 4

_STAGES: Mapping[int, PrintStage] = MappingProxyType(
    {
        number: stage
        for stage, numbers in {
            PrintStage.BED_LEVELING: (1, 40, 47, 48),
            PrintStage.BED_HEATING: (2, 54),
            PrintStage.BED_COOLING: (50,),
            PrintStage.VIBRATION_CALIBRATION: (3, 25),
            PrintStage.FLOW_CALIBRATION: (8, 19, 51),
            PrintStage.SENSOR_CALIBRATION: (12, 18, 36, 37, 38, 39, 45, 46, 53),
            PrintStage.TEMPERATURE_CHECK: (15,),
            PrintStage.BED_SCANNING: (9, 11),
            PrintStage.FIRST_LAYER_INSPECTION: (10,),
            PrintStage.HOMING: (13,),
            PrintStage.NOZZLE_CLEANING: (14,),
            PrintStage.HOTEND_HEATING: (7, 64),
            PrintStage.HOTEND_COOLING: (69,),
            PrintStage.CHAMBER_HEATING: (49, 63),
            PrintStage.CHAMBER_COOLING: (29,),
            PrintStage.FILAMENT_CHANGE: (4,),
            PrintStage.FILAMENT_LOADING: (24,),
            PrintStage.FILAMENT_UNLOADING: (_UNLOADING,),
            PrintStage.PREPARING: (52, 55, 58, 66, 72, 76, 77, 82),
            PrintStage.PAUSED_BY_USER: (16,),
            PrintStage.PAUSED_BY_FILE: (5, 30),
            PrintStage.PAUSED_FILAMENT_RUNOUT: (6,),
            PrintStage.PAUSED_COVER_OPEN: (17, 42),
            PrintStage.PAUSED_NOZZLE_TEMPERATURE: (20,),
            PrintStage.PAUSED_BED_TEMPERATURE: (21,),
            PrintStage.PAUSED_CHAMBER_TEMPERATURE: (28,),
            PrintStage.PAUSED_SKIPPED_STEP: (23,),
            PrintStage.PAUSED_AMS_DISCONNECTED: (26,),
            PrintStage.PAUSED_FAN: (27,),
            PrintStage.PAUSED_NOZZLE_COVERED: (32,),
            PrintStage.PAUSED_CUTTER: (33,),
            PrintStage.PAUSED_FIRST_LAYER: (34,),
            PrintStage.PAUSED_NOZZLE_CLOGGED: (35,),
        }.items()
        for number in numbers
    }
)


class StageReader:
    """Follow one printer's stage, whose parts arrive in separate reports."""

    def __init__(self) -> None:
        self._reported = False
        self._state: str | None = None
        self._number: int | None = None
        self._progress: dict[str, int | None] = {}

    def follow(self, report: Mapping[str, object]) -> dict[str, str | None]:
        """The ``stage`` field this report settles, or nothing without stages."""
        state = report.get("gcode_state")
        if state not in (None, ""):
            now = str(state).lower()
            if now in _ACTIVE and self._state not in (None, *_ACTIVE):
                self._number = None
                self._progress = {}
            self._state = now
        if "stg_cur" in report:
            self._reported = True
            self._number = telemetry_counter(report["stg_cur"])
        for name in _PROGRESS:
            if name in report:
                self._progress[name] = telemetry_counter(report[name])
        if not self._reported:
            return {}
        stage = self._stage()
        return {"stage": None if stage is None else stage.value}

    def _stage(self) -> PrintStage | None:
        if self._state not in _ACTIVE:
            return None
        if self._number == _UNLOADING and self._printed_everything():
            return PrintStage.FINAL_FILAMENT_UNLOADING
        if self._ends_without_unloading():
            return PrintStage.FINISHING
        if self._number is None:
            return None
        stage = _STAGES.get(self._number)
        if stage in PAUSED_STAGES and self._state != "pause":
            return None
        return stage

    def _printed_every_layer(self) -> bool:
        layers = self._progress.get("total_layer_num")
        return bool(layers and self._progress.get("layer_num") == layers)

    def _printed_everything(self) -> bool:
        return self._progress.get("mc_percent") == 100 or self._printed_every_layer()

    def _ends_without_unloading(self) -> bool:
        """Some models never report the last unloading, only this step of the end.

        A print by object can reach its last layer early, so one sign is not enough.
        """
        return (
            self._state == "running"
            and self._progress.get("mc_print_sub_stage") == _ENDING_STEP
            and self._printed_every_layer()
        )
