"""Read what an Elegoo Centauri says is wrong, as its codes and closed values.

A Carbon 2 lists the codes of its problems in every status. Their meanings are those
of the error page on Elegoo's wiki. A Carbon only gives the number of its last print
error, which the SDCP V3.0.0 document explains. Elegoo gives no code a severity.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from .faults import (
    MOST_FAULTS,
    FaultCause,
    FaultSeverity,
    MaintenanceTask,
    fault_record,
)

_CODE = re.compile(r"[1-9][0-9]{0,4}")
_HIGHEST_CODE = 99_999
_STOPPED = frozenset({"paused", "error"})

_RUNOUT = 1211
_FILTER_OR_RUNOUT = 109
_WORKING = frozenset({"printing", "paused", "busy"})
_PAUSING, _PAUSED = 2501, 2502


def _by_code(
    causes: Mapping[FaultCause, tuple[int, ...]],
) -> Mapping[int, FaultCause]:
    return MappingProxyType(
        {code: cause for cause, codes in causes.items() for code in codes}
    )


_CARBON_CAUSES = _by_code(
    {
        FaultCause.FILE_DAMAGED: (1, 2),
        FaultCause.FILE_FOR_ANOTHER_PRINTER: (3, 4, 5),
    }
)
_CARBON_2_CAUSES = _by_code(
    {
        FaultCause.BED_NOT_HEATING: (101,),
        FaultCause.BED_TEMPERATURE_SENSOR: (102,),
        FaultCause.NOZZLE_NOT_HEATING: (103,),
        FaultCause.NOZZLE_TEMPERATURE_SENSOR: (104,),
        FaultCause.CHAMBER_TEMPERATURE_SENSOR: (205, 206),
        FaultCause.Z_MOTOR: (304,),
        FaultCause.LEVELING_SENSOR: (605, 802),
        FaultCause.MAINBOARD_FAN: (701,),
        FaultCause.HOTEND_FAN: (702,),
        FaultCause.PART_FAN: (703,),
        FaultCause.LEVELING_FAILED: (704,),
        FaultCause.AUXILIARY_FAN: (705,),
        FaultCause.CHAMBER_FAN: (706,),
        FaultCause.TOOLHEAD_COVER_OFF: (707,),
        FaultCause.TOOLHEAD_DISCONNECTED: (801,),
        FaultCause.AIR_VENT: (1101, 1102),
        FaultCause.FILAMENT_RUNOUT: (_RUNOUT, _FILTER_OR_RUNOUT),
        FaultCause.FILAMENT_STUCK: (1220, 1252, 1265, 1266, 1267),
        FaultCause.FILAMENT_CUTTER: (1231, 1232),
        FaultCause.FILAMENT_NOT_LOADED: (1241,),
        FaultCause.FILAMENT_STATION_JAM: (1242, 1251),
        FaultCause.FILAMENT_NOT_EXTRUDING: (1243, 1263, 1264),
        FaultCause.CLOUD_UNREACHABLE: (2002, 2003),
    }
)
_MAINTENANCE = MappingProxyType({_FILTER_OR_RUNOUT: MaintenanceTask.REPLACE_AIR_FILTER})


@dataclass(frozen=True)
class ElegooFaults:
    active: tuple[dict[str, str | None], ...] = ()
    maintenance: tuple[dict[str, str], ...] = ()

    def section(self) -> dict[str, object]:
        """The ``faults`` section of a published status."""
        return {"active": list(self.active), "maintenance": list(self.maintenance)}

    def stop_code(self, state: str) -> str | None:
        """The code that best explains why a print stopped, or None while it runs."""
        if state not in _STOPPED:
            return None
        faults = [
            fault for fault in self.active if fault["severity"] != FaultSeverity.NOTICE
        ]
        named = next((fault for fault in faults if fault["cause"]), None)
        fault = named or next(iter(faults), None)
        return fault["code"] if fault else None


def fault_code(value: object) -> str | None:
    """A code this module wrote, read again."""
    return value if isinstance(value, str) and _CODE.fullmatch(value) else None


def stopping_fault(
    message: object, *, carbon_2: bool
) -> tuple[str, FaultCause | None] | None:
    """The code a stopped print published and its cause when known."""
    code = fault_code(message)
    if code is None:
        return None
    causes = _CARBON_2_CAUSES if carbon_2 else _CARBON_CAUSES
    return code, causes.get(int(code))


def faults_of(state: str, raw: Mapping[str, object]) -> ElegooFaults:
    """The faults a status lists. ``state`` is the one PrintStash shows for it."""
    if "_cc2" in raw:
        return _carbon_2_faults(state, raw["_cc2"])
    info = raw.get("PrintInfo")
    number = _code(info.get("ErrorNumber")) if isinstance(info, Mapping) else None
    if state not in _STOPPED or number is None:
        return ElegooFaults()
    return ElegooFaults(active=(_fault(number, _CARBON_CAUSES),))


def _code(value: object) -> int | None:
    return value if type(value) is int and 0 < value <= _HIGHEST_CODE else None


def _fault(code: int, causes: Mapping[int, FaultCause]) -> dict[str, str | None]:
    cause = causes.get(code)
    return fault_record(
        str(code),
        severity=FaultSeverity.NOTICE
        if cause is FaultCause.CLOUD_UNREACHABLE
        else None,
        cause=cause,
    )


def _carbon_2_faults(state: str, status: object) -> ElegooFaults:
    listed = status.get("exception_status") if isinstance(status, Mapping) else None
    if not isinstance(status, Mapping) or not isinstance(listed, list):
        return ElegooFaults()
    codes = dict.fromkeys(code for item in listed if (code := _code(item)))
    upkeep = _MAINTENANCE.keys()
    if _may_be_a_swap(state, status.get("sub_status")):
        codes.pop(_RUNOUT, None)
    elif _ran_out_without_a_canvas(state, codes, status.get("filament_detected")):
        upkeep = upkeep - {_FILTER_OR_RUNOUT}
    faults = [code for code in codes if code not in upkeep][:MOST_FAULTS]
    return ElegooFaults(
        active=tuple(_fault(code, _CARBON_2_CAUSES) for code in faults),
        maintenance=tuple(
            {"code": str(code), "task": _MAINTENANCE[code].value}
            for code in codes
            if code in upkeep
        ),
    )


def _may_be_a_swap(state: str, sub_status: object) -> bool:
    """A Carbon 2 also raises the runout code while it changes colour by itself."""
    return state in _WORKING and sub_status not in (_PAUSING, _PAUSED)


def _ran_out_without_a_canvas(
    state: str, codes: Collection[int], filament_detected: object
) -> bool:
    """Whether 109 is a runout. Elegoo gives that code two meanings.

    It is a worn air filter, and on a Carbon 2 without a Canvas also a spool that ran
    out in a print. A Canvas has a runout code of its own.
    """
    return state in _STOPPED and _RUNOUT not in codes and filament_detected == 0
