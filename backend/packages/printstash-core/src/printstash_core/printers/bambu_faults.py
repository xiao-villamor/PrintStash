"""Read what a Bambu printer says is wrong, as codes and closed values.

A printer reports faults in two ways: a list of health messages, each with a
severity and the part it is about, and the single error of the current print.

Some health messages only ask for upkeep and stay until a person confirms it on
the printer. Bambu gives them the level of a notification, which its wiki
defines as "no impact, prompt only", and says in its public code list what each
one asks for. A code whose published text is not about upkeep stays a fault.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType

from .bambu_run_state import cancelled_at_the_printer

_MOST_FAULTS = 16
_CODE = re.compile(r"[0-9A-F]{4}_[0-9A-F]{4}(?:_[0-9A-F]{4}_[0-9A-F]{4})?")
_ROUTINE = frozenset({"0C00_0300_0003_000B"})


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


class MaintenanceTask(StrEnum):
    """The upkeep a printer asks for."""

    CLEAN_CARBON_RODS = "clean_carbon_rods"
    LUBRICATE_LEAD_SCREWS = "lubricate_lead_screws"
    LUBRICATE_LINEAR_RODS = "lubricate_linear_rods"
    LUBRICATE_RAILS = "lubricate_rails"
    CLEAN_HOTEND_CHANGER = "clean_hotend_changer"
    CHECK_HOTEND_LATCH = "check_hotend_latch"
    CLEAN_AIR_FILTER = "clean_air_filter"
    CLEAN_LASER = "clean_laser"
    REPLACE_AIR_FILTER = "replace_air_filter"


_MAINTENANCE = MappingProxyType(
    {
        "0501_0400_0003_0001": MaintenanceTask.CLEAN_CARBON_RODS,
        "0501_0400_0003_0002": MaintenanceTask.LUBRICATE_LEAD_SCREWS,
        "0501_0400_0003_0003": MaintenanceTask.LUBRICATE_LINEAR_RODS,
        "0501_0400_0003_0004": MaintenanceTask.LUBRICATE_RAILS,
        "0501_0400_0003_0005": MaintenanceTask.CLEAN_HOTEND_CHANGER,
        "0501_0400_0003_0006": MaintenanceTask.CHECK_HOTEND_LATCH,
        "0501_0400_0003_0007": MaintenanceTask.CLEAN_AIR_FILTER,
        "0501_0400_0003_0010": MaintenanceTask.CLEAN_LASER,
        "2900_0000_0003_0001": MaintenanceTask.REPLACE_AIR_FILTER,
    }
)
_SEVERITIES = MappingProxyType(
    {
        1: FaultSeverity.FATAL,
        2: FaultSeverity.SERIOUS,
        3: FaultSeverity.COMMON,
        4: FaultSeverity.NOTICE,
    }
)
_PARTS = MappingProxyType(
    {
        0x03: FaultPart.MOTION,
        0x05: FaultPart.MAINBOARD,
        0x07: FaultPart.AMS,
        0x08: FaultPart.TOOLHEAD,
        0x0C: FaultPart.CAMERA,
        0x18: FaultPart.AMS,
    }
)
_HEALTH_CAUSES = MappingProxyType(
    {"0300_0100_0001_0007": FaultCause.BED_TEMPERATURE_SENSOR}
)
_FEED_CAUSES = MappingProxyType(
    {0x8006: FaultCause.FILAMENT_NOT_FED, 0x8011: FaultCause.FILAMENT_RUNOUT}
)
_PRINT_CAUSES = MappingProxyType({0x05008051: FaultCause.WRONG_BUILD_PLATE})


def _word(value: object) -> int | None:
    if isinstance(value, str) and value.isdecimal():
        value = int(value)
    return value if type(value) is int and 0 < value < 2**32 else None


def code_word(value: object) -> str | None:
    """One 32-bit number of a fault, written the way Bambu writes it."""
    word = 0 if value in (0, "0") else _word(value)
    return None if word is None else _grouped(word)


def fault_code(value: object) -> str | None:
    """A code this module wrote, read again."""
    return value if isinstance(value, str) and _CODE.fullmatch(value) else None


def _grouped(*words: int) -> str:
    return "_".join(f"{word >> 16:04X}_{word & 0xFFFF:04X}" for word in words)


def _fault(
    code: str,
    severity: FaultSeverity | None,
    part: FaultPart | None,
    cause: FaultCause | None,
) -> dict[str, str | None]:
    return {
        "code": code,
        "severity": severity and severity.value,
        "part": part and part.value,
        "cause": cause and cause.value,
    }


def _health_words(item: object) -> tuple[int, int] | None:
    if not isinstance(item, dict):
        return None
    attribute, number = _word(item.get("attr")), _word(item.get("code"))
    return None if attribute is None or number is None else (attribute, number)


def _health_fault(attribute: int, number: int) -> dict[str, str | None] | None:
    code = _grouped(attribute, number)
    if code in _ROUTINE or code in _MAINTENANCE:
        return None
    return _fault(
        code,
        _SEVERITIES.get(number >> 16),
        _PARTS.get(attribute >> 24),
        _HEALTH_CAUSES.get(code),
    )


def _print_error(value: object) -> dict[str, str | None] | None:
    error = _word(value)
    if error is None or cancelled_at_the_printer(error):
        return None
    part = _PARTS.get(error >> 24)
    cause = (
        _FEED_CAUSES.get(error & 0xFFFF)
        if part is FaultPart.AMS
        else _PRINT_CAUSES.get(error)
    )
    return _fault(_grouped(error), None, part, cause)


def stopping_fault(error: object) -> tuple[str, FaultCause | None] | None:
    """The code of a print error and its cause when known, or None without a fault."""
    fault = _print_error(error)
    code = fault_code(fault["code"]) if fault else None
    if fault is None or code is None:
        return None
    return code, FaultCause(fault["cause"]) if fault["cause"] else None


class FaultReader:
    """Keep the faults of one printer, whose two sources arrive separately."""

    def __init__(self) -> None:
        self._health: list[dict[str, str | None]] = []
        self._maintenance: list[dict[str, str]] = []
        self._error: dict[str, str | None] | None = None

    def follow(self, report: Mapping[str, object]) -> dict[str, object]:
        """The ``faults`` section this report settles, or nothing."""
        listed = report.get("hms")
        if not isinstance(listed, list) and "print_error" not in report:
            return {}
        if isinstance(listed, list):
            words = [pair for item in listed if (pair := _health_words(item))]
            read = (_health_fault(*pair) for pair in words)
            self._health = [item for item in read if item][:_MOST_FAULTS]
            asked = dict.fromkeys(_grouped(*pair) for pair in words)
            self._maintenance = [
                {"code": code, "task": _MAINTENANCE[code].value}
                for code in asked
                if code in _MAINTENANCE
            ]
        if "print_error" in report:
            self._error = _print_error(report["print_error"])
        active = [self._error, *self._health] if self._error else list(self._health)
        return {"faults": {"active": active, "maintenance": list(self._maintenance)}}
