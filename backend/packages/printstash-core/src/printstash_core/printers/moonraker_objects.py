"""Objects of a Klipper print, from its standard ``exclude_object`` module.

The full reading carries every name and outline. ``ObjectCounts`` leaves two numbers of
it in the status, which PrintStash stores on each change and sends to every open screen.
The names are read only when a person asks for them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from math import isfinite
from typing import Any

from .models import PrintObject

_OBJECT = "exclude_object"
_COUNTS = "print_objects"
_PLAIN_NAME = re.compile(r"[^\s\x00-\x1f\x7f\"'\\#*;]+")
_SPACED_NAME = re.compile(r"[^\x00-\x1f\x7f\"'\\#*;]+")

EXCLUDE_OBJECT_OBJECTS: dict[str, list[str] | None] = {
    _OBJECT: ["objects", "excluded_objects"]
}
PRINT_OBJECTS_QUERY: dict[str, list[str] | None] = {
    "webhooks": ["state"],
    "print_stats": ["state", "filename"],
    _OBJECT: ["objects", "excluded_objects", "current_object"],
}


def _announced(value: object) -> dict[str, Mapping[str, Any]]:
    """The objects that Klipper can name, each once and in its order."""
    listed: dict[str, Mapping[str, Any]] = {}
    for entry in value if isinstance(value, list) else ():
        name = entry.get("name") if isinstance(entry, Mapping) else None
        if isinstance(name, str) and name:
            listed.setdefault(name, entry)
    return listed


def _excluded(value: object) -> frozenset[str]:
    names = value if isinstance(value, list) else ()
    return frozenset(name for name in names if isinstance(name, str))


def _center(value: object) -> tuple[float, float] | None:
    match value:
        case [int() | float() as x, int() | float() as y, *_] if not (
            isinstance(x, bool) or isinstance(y, bool)
        ):
            return (float(x), float(y)) if isfinite(x) and isfinite(y) else None
        case _:
            return None


def print_objects(reading: object) -> tuple[PrintObject, ...]:
    """The objects of one full reading. None for a printer without the module."""
    if not isinstance(reading, Mapping):
        return ()
    skipped = _excluded(reading.get("excluded_objects"))
    current = reading.get("current_object")
    return tuple(
        PrintObject(
            name=name,
            center=_center(entry.get("center")),
            skipped=name in skipped,
            printing=name == current,
        )
        for name, entry in _announced(reading.get("objects")).items()
    )


def skip_script(name: str) -> str | None:
    """The command that skips one object, or None for a name that could end it early."""
    if _PLAIN_NAME.fullmatch(name):
        return f"EXCLUDE_OBJECT NAME={name}"
    if _SPACED_NAME.fullmatch(name):
        return f'EXCLUDE_OBJECT NAME="{name}"'
    return None


class ObjectCounts:
    """How many objects the print has and how many are skipped, over one subscription.

    Klipper sends only the field that changed, so the other one is kept.
    """

    def __init__(self) -> None:
        self._announced: frozenset[str] = frozenset()
        self._excluded: frozenset[str] = frozenset()

    def reduce(self, status: Mapping[str, Any]) -> dict[str, Any]:
        shared = dict(status)
        reading = shared.pop(_OBJECT, None)
        if not isinstance(reading, Mapping):
            return shared
        if "objects" in reading:
            self._announced = frozenset(_announced(reading["objects"]))
        if "excluded_objects" in reading:
            self._excluded = _excluded(reading["excluded_objects"])
        shared[_COUNTS] = {
            "count": len(self._announced),
            "skipped": len(self._announced & self._excluded),
        }
        return shared
