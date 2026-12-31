"""What a person can decide about a Bambu print when it starts."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType

from .models import ProviderError

START_OPTION_UNSUPPORTED = "start_option_unsupported"


class StartOption(StrEnum):
    BED_LEVELLING = "bed_levelling"
    FLOW_CALIBRATION = "flow_calibration"
    TIMELAPSE = "timelapse"
    FIRST_LAYER_INSPECTION = "first_layer_inspection"


_LOGICAL = MappingProxyType(
    {
        StartOption.BED_LEVELLING: "bed_leveling",
        StartOption.FLOW_CALIBRATION: "flow_cali",
        StartOption.TIMELAPSE: "timelapse",
        StartOption.FIRST_LAYER_INSPECTION: "layer_inspect",
    }
)
_NUMERIC = MappingProxyType(
    {
        StartOption.BED_LEVELLING: "auto_bed_leveling",
        StartOption.FLOW_CALIBRATION: "extrude_cali_flag",
    }
)


def start_option_fields(
    supported: frozenset[StartOption], chosen: Mapping[StartOption, bool]
) -> dict[str, bool | int]:
    """The start fields for the options someone chose.

    An option nobody chose is left out, so the printer decides it. The logical
    fields must be booleans. Newer models read the numeric ones and calibrate
    anyway when those are missing.
    """
    if not chosen.keys() <= supported:
        raise ProviderError(START_OPTION_UNSUPPORTED, code=START_OPTION_UNSUPPORTED)
    fields: dict[str, bool | int] = {}
    for option, enabled in chosen.items():
        fields[_LOGICAL[option]] = enabled
        if (numeric := _NUMERIC.get(option)) is not None:
            fields[numeric] = int(enabled)
    return fields
