"""What a printer says is wrong, as closed values every maker shares.

A maker's own reader turns its codes into these. A code without a published meaning
stays a fault with no cause, so a person still sees the code.
"""

from __future__ import annotations

from enum import StrEnum

MOST_FAULTS = 16


class FaultSeverity(StrEnum):
    FATAL = "fatal"
    SERIOUS = "serious"
    COMMON = "common"
    NOTICE = "notice"


class FaultPart(StrEnum):
    MOTION = "motion"
    MAINBOARD = "mainboard"
    AMS = "ams"
    TOOLHEAD = "toolhead"
    CAMERA = "camera"


class FaultCause(StrEnum):
    BED_TEMPERATURE_SENSOR = "bed_temperature_sensor"
    FILAMENT_NOT_FED = "filament_not_fed"
    FILAMENT_RUNOUT = "filament_runout"
    WRONG_BUILD_PLATE = "wrong_build_plate"
    BED_NOT_HEATING = "bed_not_heating"
    NOZZLE_NOT_HEATING = "nozzle_not_heating"
    NOZZLE_TEMPERATURE_SENSOR = "nozzle_temperature_sensor"
    CHAMBER_TEMPERATURE_SENSOR = "chamber_temperature_sensor"
    Z_MOTOR = "z_motor"
    LEVELING_SENSOR = "leveling_sensor"
    LEVELING_FAILED = "leveling_failed"
    MAINBOARD_FAN = "mainboard_fan"
    HOTEND_FAN = "hotend_fan"
    PART_FAN = "part_fan"
    AUXILIARY_FAN = "auxiliary_fan"
    CHAMBER_FAN = "chamber_fan"
    TOOLHEAD_COVER_OFF = "toolhead_cover_off"
    TOOLHEAD_DISCONNECTED = "toolhead_disconnected"
    AIR_VENT = "air_vent"
    FILAMENT_NOT_LOADED = "filament_not_loaded"
    FILAMENT_STATION_JAM = "filament_station_jam"
    FILAMENT_NOT_EXTRUDING = "filament_not_extruding"
    FILAMENT_STUCK = "filament_stuck"
    FILAMENT_CUTTER = "filament_cutter"
    CLOUD_UNREACHABLE = "cloud_unreachable"
    FILE_DAMAGED = "file_damaged"
    FILE_FOR_ANOTHER_PRINTER = "file_for_another_printer"


class MaintenanceTask(StrEnum):
    """The upkeep a printer asks for."""

    CLEAN_CARBON_RODS = "clean_carbon_rods"
    LUBRICATE_LEAD_SCREWS = "lubricate_lead_screws"
    LUBRICATE_LINEAR_RODS = "lubricate_linear_rods"
    LUBRICATE_RAILS = "lubricate_rails"
    CLEAN_HOTEND_CHANGER = "clean_hotend_changer"
    REPLACE_HOTEND_LATCH = "replace_hotend_latch"
    CLEAN_AIR_FILTER = "clean_air_filter"
    CLEAN_LASER = "clean_laser"
    REPLACE_AIR_FILTER = "replace_air_filter"


def fault_record(
    code: str,
    *,
    severity: FaultSeverity | None = None,
    part: FaultPart | None = None,
    cause: FaultCause | None = None,
) -> dict[str, str | None]:
    """One active fault as a published status carries it."""
    return {
        "code": code,
        "severity": severity and severity.value,
        "part": part and part.value,
        "cause": cause and cause.value,
    }
