"""Static Klipper tool and fan readings for the Moonraker emulator."""

from __future__ import annotations

from enum import StrEnum


def tool_reading(temperature: float, target: float) -> dict[str, float | bool]:
    return {
        "temperature": temperature,
        "target": target,
        "can_extrude": temperature >= 170,
    }


class MoonrakerProfile(StrEnum):
    SNAPMAKER_U1 = "snapmaker_u1"
    SOVOL_SV08 = "sovol_sv08"
    SOVOL_SV08_MAX = "sovol_sv08_max"
    SOVOL_SV06_ACE = "sovol_sv06_ace"
    SOVOL_SV06_PLUS_ACE = "sovol_sv06_plus_ace"
    SOVOL_ZERO = "sovol_zero"
    CREALITY_K2 = "creality_k2"

    @property
    def has_spoolman(self) -> bool:
        """Whether its Moonraker is configured with the Spoolman component."""
        return self is not MoonrakerProfile.CREALITY_K2

    def readings(self, active_extruder: str) -> dict[str, dict[str, float | bool]]:
        match self:
            case MoonrakerProfile.SNAPMAKER_U1:
                tools = {
                    "extruder": tool_reading(31, 0),
                    "extruder1": tool_reading(42, 0),
                    "extruder2": tool_reading(220, 220),
                    "extruder3": tool_reading(205, 205),
                    "fan": {"speed": 0.0},
                    "fan_generic e1_fan": {"speed": 0.1},
                    "fan_generic e2_fan": {"speed": 0.6},
                    "fan_generic e3_fan": {"speed": 0.4},
                    "fan_generic cavity_fan": {"speed": 0.25},
                }
                if active_extruder in ("extruder1", "extruder2", "extruder3"):
                    tools["fan"] = tools[f"fan_generic e{active_extruder[-1]}_fan"]
                return tools
            case MoonrakerProfile.SOVOL_SV06_ACE | MoonrakerProfile.SOVOL_SV06_PLUS_ACE:
                return {"extruder": tool_reading(215, 215), "fan": {"speed": 0.6}}
            case MoonrakerProfile.SOVOL_SV08 | MoonrakerProfile.SOVOL_SV08_MAX:
                readings = {
                    "extruder": tool_reading(215, 215),
                    "fan_generic fan0": {"speed": 0.6},
                    "fan_generic fan1": {"speed": 0.6},
                    "fan_generic fan3": {"speed": 0.25},
                }
                if self is MoonrakerProfile.SOVOL_SV08_MAX:
                    readings["fan_generic fan2"] = {"speed": 0.4}
                return readings
            case MoonrakerProfile.SOVOL_ZERO:
                return {
                    "extruder": tool_reading(215, 215),
                    "fan_generic fan0": {"speed": 0.6},
                    "fan_generic fan2": {"speed": 0.4},
                    "temperature_fan exhaust_fan": {
                        "speed": 0.8,
                        "temperature": 32.0,
                        "target": 30.0,
                    },
                }
            case MoonrakerProfile.CREALITY_K2:
                return {
                    "extruder": tool_reading(215, 215),
                    "output_pin fan0": {"value": 0.6},
                    "output_pin fan1": {"value": 0.3},
                    "output_pin fan2": {"value": 0.1},
                    "temperature_fan chamber_fan": {
                        "speed": 0.0,
                        "temperature": 33.0,
                        "target": 35.0,
                    },
                }
