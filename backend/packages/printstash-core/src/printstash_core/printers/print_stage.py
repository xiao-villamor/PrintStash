"""What a printer is doing while a print is open, as a closed set of values."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum


class PrintStage(StrEnum):
    HEATING = "heating"
    BED_LEVELING = "bed_leveling"
    BED_HEATING = "bed_heating"
    BED_COOLING = "bed_cooling"
    VIBRATION_CALIBRATION = "vibration_calibration"
    FLOW_CALIBRATION = "flow_calibration"
    SENSOR_CALIBRATION = "sensor_calibration"
    TEMPERATURE_CHECK = "temperature_check"
    BED_SCANNING = "bed_scanning"
    FIRST_LAYER_INSPECTION = "first_layer_inspection"
    HOMING = "homing"
    NOZZLE_CLEANING = "nozzle_cleaning"
    HOTEND_HEATING = "hotend_heating"
    HOTEND_COOLING = "hotend_cooling"
    CHAMBER_HEATING = "chamber_heating"
    CHAMBER_COOLING = "chamber_cooling"
    FILAMENT_CHANGE = "filament_change"
    FILAMENT_LOADING = "filament_loading"
    FILAMENT_UNLOADING = "filament_unloading"
    FINAL_FILAMENT_UNLOADING = "final_filament_unloading"
    FINISHING = "finishing"
    PREPARING = "preparing"
    PAUSED_BY_USER = "paused_by_user"
    PAUSED_BY_FILE = "paused_by_file"
    PAUSED_BY_APP = "paused_by_app"
    PAUSED_BY_PRINTER = "paused_by_printer"
    PAUSED_NO_FLOW = "paused_no_flow"
    PAUSED_FILAMENT_RUNOUT = "paused_filament_runout"
    PAUSED_COVER_OPEN = "paused_cover_open"
    PAUSED_NOZZLE_TEMPERATURE = "paused_nozzle_temperature"
    PAUSED_BED_TEMPERATURE = "paused_bed_temperature"
    PAUSED_CHAMBER_TEMPERATURE = "paused_chamber_temperature"
    PAUSED_SKIPPED_STEP = "paused_skipped_step"
    PAUSED_AMS_DISCONNECTED = "paused_ams_disconnected"
    PAUSED_FAN = "paused_fan"
    PAUSED_NOZZLE_COVERED = "paused_nozzle_covered"
    PAUSED_CUTTER = "paused_cutter"
    PAUSED_FIRST_LAYER = "paused_first_layer"
    PAUSED_NOZZLE_CLOGGED = "paused_nozzle_clogged"


PAUSED_STAGES = frozenset(
    stage for stage in PrintStage if stage.value.startswith("paused_")
)


def reported_stage(print_stats: Mapping[str, object]) -> PrintStage | None:
    """The stage in a published status, or None when the printer names none."""
    value = print_stats.get("stage")
    return PrintStage(value) if isinstance(value, str) else None
