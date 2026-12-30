"""The fields of a printer's messages that may leave PrintStash.

File and job names, serials, addresses, tags and spool identities have no
place here. Adding a field is a decision about privacy.
"""

from __future__ import annotations

from .bambu_ams import AmsModel
from .bambu_device import DeveloperMode, firmware_version, signal_dbm
from .bambu_faults import code_word
from .bambu_faults import fault_code as bambu_fault_code
from .bambu_nozzles import NozzleSide, nozzle_state, packed_degrees
from .elegoo_faults import fault_code as elegoo_fault_code
from .faults import FaultCause, FaultPart, FaultSeverity, MaintenanceTask
from .models import CHAMBER_SENSOR, PrinterLight, SpeedProfile
from .print_stage import PrintStage
from .redaction import Every, Flag, Number, OneOf, Reads, Record

_COUNT = Number(0, 100_000)
_SECONDS = Number(0, 10_000_000)
_PERCENT = Number(0, 100)
_FRACTION = Number(0, 1)
_DEGREES = Number(-50, 500)
_MATERIAL = OneOf(
    *("PLA", "PLA-CF", "PLA-S", "PETG", "PETG-CF", "PCTG", "ABS", "ABS-GF", "ASA"),
    *("ASA-CF", "TPU", "TPU-AMS", "PA", "PA-CF", "PA-GF", "PA-S", "PA6-CF", "PA6-GF"),
    *("PAHT-CF", "PC", "PET-CF", "PP", "PPA-CF", "PPS", "PPS-CF", "PVA", "BVOH"),
    *("HIPS", "EVA", "PE", "PHA", ""),
)


def _fault_code(value: object) -> str | None:
    return bambu_fault_code(value) or elegoo_fault_code(value)


_HEATER = Record({"temperature": _DEGREES, "target": _DEGREES, "power": _FRACTION})
_NOZZLE = Record(
    {"side": OneOf(*NozzleSide), "temperature": _DEGREES, "target": _DEGREES}
)

STATUS = Record(
    {
        "print_stats": Record(
            {
                "state": OneOf(
                    *("standby", "printing", "paused", "complete", "cancelled"),
                    *("error", "idle", "busy", "offline"),
                ),
                "stage": OneOf(*PrintStage),
                "remaining_minutes": _COUNT,
                "print_duration": _SECONDS,
                "total_duration": _SECONDS,
                "filament_used": Number(0, 10_000_000),
                "external_current_layer": _COUNT,
                "external_total_layers": _COUNT,
                "external_plate_index": _COUNT,
                "external_nozzle_diameter": Number(0, 5),
            }
        ),
        "virtual_sdcard": Record({"progress": _FRACTION, "is_active": Flag()}),
        "webhooks": Record({"state": OneOf("ready", "startup", "shutdown", "error")}),
        "extruder": _HEATER,
        "temperature_sensor nozzle T0": _NOZZLE,
        "temperature_sensor nozzle T1": _NOZZLE,
        "toolhead": Record({"extruder": OneOf("extruder", "extruder1")}),
        "heater_bed": _HEATER,
        CHAMBER_SENSOR: _HEATER,
        "heater_generic chamber": _HEATER,
        "fan": Record({"speed": _FRACTION}),
        "gcode_move": Record({"speed_factor": Number(0, 20)}),
        "print_objects": Record(
            {"count": Number(0, 10_000), "skipped": Number(0, 10_000)}
        ),
        "bambu_storage": Record({"card_present": Flag()}),
        "device": Record(
            {
                "firmware": Reads(firmware_version),
                "wifi_dbm": Number(-120, 0),
                "developer_mode": OneOf(*DeveloperMode),
                "lights": Every(
                    Record({"light": OneOf(*PrinterLight), "on": Flag()}),
                    most=len(PrinterLight),
                ),
                "speed_profile": OneOf(*SpeedProfile),
            }
        ),
        "faults": Record(
            {
                "active": Every(
                    Record(
                        {
                            "code": Reads(_fault_code),
                            "severity": OneOf(*FaultSeverity),
                            "part": OneOf(*FaultPart),
                            "cause": OneOf(*FaultCause),
                        }
                    ),
                    20,
                ),
                "maintenance": Every(
                    Record(
                        {
                            "code": Reads(_fault_code),
                            "task": OneOf(*MaintenanceTask),
                        }
                    ),
                    len(MaintenanceTask),
                ),
            }
        ),
        "material_units": Record(
            {
                "units": Every(
                    Record(
                        {
                            "unit": Number(0, 255),
                            "model": OneOf(*AmsModel),
                            "humidity_percent": _PERCENT,
                            "dryness": Number(1, 5),
                            "temperature": _DEGREES,
                            "drying_minutes": _COUNT,
                        }
                    ),
                    20,
                )
            }
        ),
    }
)

_TRAY = Record({"id": Number(0, 255), "state": Number(0, 255), "tray_type": _MATERIAL})

BAMBU_MESSAGE = Record(
    {
        "print": Record(
            {
                "command": OneOf(
                    *("push_status", "project_file", "gcode_file", "pause", "resume"),
                    *("stop", "ams_control", "ams_change_filament", "gcode_line"),
                    *("print_speed", "ams_filament_setting", "ams_user_setting"),
                ),
                "msg": Number(0, 10),
                "result": OneOf("success", "failed", "SUCCESS", "FAIL"),
                "gcode_state": OneOf(
                    *("IDLE", "PREPARE", "SLICING", "RUNNING", "PAUSE", "FINISH"),
                    *("FAILED", "INIT", "OFFLINE", "UNKNOWN"),
                ),
                "stg_cur": Number(-1, 255),
                "mc_print_sub_stage": Number(0, 255),
                "print_error": Reads(code_word),
                "hms": Every(
                    Record({"attr": Reads(code_word), "code": Reads(code_word)}), 20
                ),
                "mc_percent": _PERCENT,
                "mc_remaining_time": _COUNT,
                "layer_num": _COUNT,
                "total_layer_num": _COUNT,
                "nozzle_temper": _DEGREES,
                "nozzle_target_temper": _DEGREES,
                "bed_temper": _DEGREES,
                "bed_target_temper": _DEGREES,
                "chamber_temper": _DEGREES,
                "cooling_fan_speed": Number(0, 100),
                "spd_lvl": Number(0, 10),
                "spd_mag": Number(0, 1000),
                "nozzle_diameter": Number(0, 5),
                "nozzle_type": OneOf("stainless_steel", "hardened_steel"),
                "sdcard": Flag(),
                "wifi_signal": Reads(signal_dbm),
                "ams": Record(
                    {
                        "ams": Every(
                            Record(
                                {
                                    "id": Number(0, 255),
                                    "humidity": Number(0, 5),
                                    "humidity_raw": _PERCENT,
                                    "temp": _DEGREES,
                                    "dry_time": _COUNT,
                                    "tray": Every(_TRAY, 16),
                                }
                            ),
                            20,
                        ),
                        "tray_now": Number(0, 255),
                        "tray_tar": Number(0, 255),
                    }
                ),
                "vt_tray": _TRAY,
                "device": Record(
                    {
                        "extruder": Record(
                            {
                                "state": Reads(nozzle_state),
                                "info": Every(
                                    Record(
                                        {
                                            "id": Number(0, 15),
                                            "temp": Reads(packed_degrees),
                                        }
                                    ),
                                    15,
                                ),
                            }
                        )
                    }
                ),
            }
        ),
        "info": Record(
            {
                "command": OneOf("get_version"),
                "module": Every(
                    Record({"name": OneOf("ota"), "sw_ver": Reads(firmware_version)}),
                    40,
                ),
            }
        ),
    }
)
