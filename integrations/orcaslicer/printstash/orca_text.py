"""The way Orca writes a list of texts into one preset value (libslic3r Config.cpp)."""

from __future__ import annotations

import re

_VALUE = re.compile(r'\s*(?:"((?:[^"\\]|\\.)*)"|([^;"]*))\s*(?:;|$)', re.DOTALL)
_ESCAPES = {"n": "\n", "r": "\r"}


def split_values(text: str) -> list[str]:
    values, position = [], 0
    while position < len(text):
        match = _VALUE.match(text, position)
        if match is None:
            raise ValueError("Not a list of preset values")
        quoted, plain = match.groups()
        value = (
            plain.strip()
            if quoted is None
            else re.sub(r"\\(.)", lambda m: _ESCAPES.get(m[1], m[1]), quoted)
        )
        if value:
            values.append(value)
        position = match.end()
    return values


def join_values(values: list[str]) -> str:
    return ";".join(_written(value) for value in values)


def _written(value: str) -> str:
    if not re.search(r'[\s;\\"]', value):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return '"' + escaped.replace("\r", "\\r").replace("\n", "\\n") + '"'
