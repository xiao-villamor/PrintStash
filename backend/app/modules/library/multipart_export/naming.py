"""Names inside and outside an exported 3MF."""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence

_FALLBACK = "Part"
_MAX_FILENAME = 120
_FORBIDDEN = frozenset('<>:"/\\|?*')


def _printable(name: str) -> str:
    """``name`` on one line, without characters an XML attribute cannot hold."""
    kept = "".join(
        " " if character.isspace() else character
        for character in name
        if character.isspace()
        or (
            unicodedata.category(character) not in {"Cc", "Cs"}
            and character not in "\ufffe\uffff"
        )
    )
    return " ".join(kept.split())


def object_names(names: Sequence[str]) -> list[str]:
    """One distinct object name per part; a repeated name gets a number."""
    taken: set[str] = set()
    result = []
    for name in names:
        base = _printable(name) or _FALLBACK
        candidate, number = base, 1
        while candidate.casefold() in taken:
            number += 1
            candidate = f"{base} ({number})"
        taken.add(candidate.casefold())
        result.append(candidate)
    return result


def label(
    set_name: str, placed: Mapping[int, int], whole_set: Mapping[int, int]
) -> str:
    """What an export is called: the set's name only when it holds the whole set.

    Both mappings count copies by part id. ``whole_set`` is empty for a request
    recorded before the set's own quantities were kept with it.
    """
    if not whole_set or placed == whole_set:
        return set_name
    pieces = sum(placed.values())
    held = f"{pieces} {'piece' if pieces == 1 else 'pieces'}"
    if len(placed) != len(whole_set):
        held = f"{len(placed)} of {len(whole_set)} parts, {held}"
    return f"{set_name[: _MAX_FILENAME - len(held) - 3]} - {held}"


def filename(set_name: str) -> str:
    """The download's name, safe on every system."""
    base = "".join(
        " " if character in _FORBIDDEN else character
        for character in _printable(set_name)
    )
    base = " ".join(base.split())[:_MAX_FILENAME].strip(" .") or "Export"
    return f"{base}.3mf"
