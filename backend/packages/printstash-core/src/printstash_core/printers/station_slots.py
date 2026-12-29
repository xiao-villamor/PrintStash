"""The vocabulary every material station reader shares."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any

MAX_STATION_SLOTS = 64
MAX_NUMBER_DIGITS = 9

_MAX_TEXT_LENGTH = 128
_MAX_SPOOL_NUMBER = 2**31 - 1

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


def reported_text(value: object) -> str:
    """The text without what a database refuses, and no longer than a name needs."""
    if not isinstance(value, str):
        return ""
    storable = value.replace("\0", "").encode(errors="ignore").decode()
    return storable.strip()[:_MAX_TEXT_LENGTH].rstrip()


def reported_name(value: object) -> str | None:
    text = reported_text(value)
    return None if text.lower() in _ABSENT else text


def reported_color(value: object) -> str | None:
    """Six hex digits from ``RRGGBB`` or ``RRGGBBAA``, with or without ``#``."""
    match = _RGB.fullmatch(value.strip()) if isinstance(value, str) else None
    return match[1].upper() if match else None


def reported_spool(value: object) -> int | None:
    if type(value) is not int or not 0 < value <= _MAX_SPOOL_NUMBER:
        return None
    return value


def entry(values: object, index: int) -> object:
    """One item of a per-slot list, or ``None`` when the list does not reach it."""
    return values[index] if isinstance(values, list) and index < len(values) else None
