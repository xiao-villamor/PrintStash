"""Names inside and outside an exported 3MF."""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence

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


def filename(set_name: str, number: int, count: int) -> str:
    """The download's name: ``Set.3mf``, or ``Set 1 of 3.3mf`` for several beds."""
    base = "".join(
        " " if character in _FORBIDDEN else character
        for character in _printable(set_name)
    )
    base = " ".join(base.split())[:_MAX_FILENAME].strip(" .") or "Export"
    return f"{base}.3mf" if count == 1 else f"{base} {number} of {count}.3mf"
