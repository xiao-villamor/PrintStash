"""The step of an Elegoo Centauri print, from the numbers of its status.

The names come from Elegoo's own SDK (elegoo-link) for both models and, for the
Carbon, from its published firmware. Those two disagree about the Carbon's numbers
from 23 to 26, and nobody published the Carbon 2's from 1061 to 1066, so neither
names a step here.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from .print_stage import PrintStage

_IN_A_PRINT = frozenset({"printing", "paused"})


def _by_number(
    stages: Mapping[PrintStage, tuple[int, ...]],
) -> Mapping[int, PrintStage]:
    return MappingProxyType(
        {number: stage for stage, numbers in stages.items() for number in numbers}
    )


_CARBON = _by_number(
    {
        PrintStage.HOMING: (1,),
        PrintStage.PREPARING: (10, 11, 18, 19, 20, 21, 22),
        PrintStage.BED_LEVELING: (15,),
        PrintStage.HEATING: (16,),
        PrintStage.VIBRATION_CALIBRATION: (17,),
    }
)
_CARBON_2 = _by_number(
    {
        PrintStage.HOTEND_HEATING: (1045, 1096),
        PrintStage.BED_HEATING: (1405, 1906),
        PrintStage.HOMING: (2801, 2802),
        PrintStage.BED_LEVELING: (2901, 2902),
        PrintStage.PREPARING: (1081, 1082, 1086),
        PrintStage.FILAMENT_LOADING: (1133, 1134, 1135),
        PrintStage.FILAMENT_UNLOADING: (1144,),
    }
)


def stage_of(state: str, raw: Mapping[str, object]) -> PrintStage | None:
    """The step a status names. ``state`` is the one PrintStash shows for it."""
    if state not in _IN_A_PRINT:
        return None
    carbon_2 = "_cc2" in raw
    source = raw.get("_cc2" if carbon_2 else "PrintInfo")
    if not isinstance(source, Mapping):
        return None
    number = source.get("sub_status" if carbon_2 else "Status")
    if type(number) is not int:
        return None
    return (_CARBON_2 if carbon_2 else _CARBON).get(number)
