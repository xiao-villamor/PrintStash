"""Who paused an UltiMaker print, as the printer's local API names it.

The API document lists the sources and says only what started the pause, not why.
"""

from __future__ import annotations

from types import MappingProxyType

from .print_stage import PrintStage

PAUSE_SOURCE_PATH = "/api/v1/print_job/pause_source"
_STAGES = MappingProxyType(
    {
        "gcode": PrintStage.PAUSED_BY_FILE,
        "display": PrintStage.PAUSED_BY_USER,
        "flowsensor": PrintStage.PAUSED_NO_FLOW,
        "printer": PrintStage.PAUSED_BY_PRINTER,
        "api": PrintStage.PAUSED_BY_APP,
    }
)


def pause_stage(source: object) -> PrintStage | None:
    return _STAGES.get(source) if isinstance(source, str) else None
