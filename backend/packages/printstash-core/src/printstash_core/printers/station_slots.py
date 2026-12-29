"""The vocabulary every material station reader shares."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any

MAX_STATION_SLOTS = 64

Slot = dict[str, Any]

_RGB = re.compile(r"#?([0-9A-Fa-f]{6})(?:[0-9A-Fa-f]{2})?")
_ABSENT = frozenset({"", "none", "unknown"})


class PresenceBasis(StrEnum):
    """What makes the printer say that a slot holds a spool, or that it does not."""

    SENSOR = "sensor"
    TAG = "tag"
    DECLARED = "declared"
    UNKNOWN = "unknown"


class StationUnreadable(ValueError):
    """The station answered in a shape its reader does not know."""


def reported_name(value: object) -> str | None:
    text = value.strip() if isinstance(value, str) else ""
    return None if text.lower() in _ABSENT else text


def reported_color(value: object) -> str | None:
    """Six hex digits from ``RRGGBB`` or ``RRGGBBAA``, with or without ``#``."""
    match = _RGB.fullmatch(value.strip()) if isinstance(value, str) else None
    return match[1].upper() if match else None


def reported_spool(value: object) -> int | None:
    return value if type(value) is int and value > 0 else None


def entry(values: object, index: int) -> object:
    """One item of a per-slot list, or ``None`` when the list does not reach it."""
    return values[index] if isinstance(values, list) and index < len(values) else None
