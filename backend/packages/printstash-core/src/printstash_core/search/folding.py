"""One spelling for comparing text, whatever its accents, case or apostrophes.

The stored text keeps its own spelling. Only the Latin, Greek and Cyrillic accents
fold, because a mark in another script makes another letter. The web app folds the
same way in ``lib/search-text.ts``.
"""

from __future__ import annotations

import re
import unicodedata

APOSTROPHES = "’‘ʼ′`´"
_ACCENTS = re.compile("[\u0300-\u036f]")
_PLAIN = str.maketrans(dict.fromkeys(APOSTROPHES, "'"))


def fold(text: str) -> str:
    """*text* as every spelling of it compares."""
    if text.isascii():
        return text.lower()
    plain = _ACCENTS.sub("", unicodedata.normalize("NFD", text))
    return unicodedata.normalize("NFC", plain).translate(_PLAIN).casefold()


def fold_with_offsets(text: str) -> tuple[str, list[int]]:
    """*text* folded, with the original position of each folded character."""
    folded: list[str] = []
    offsets: list[int] = []
    for position, character in enumerate(text):
        plain = fold(character)
        if _ACCENTS.fullmatch(character):
            continue
        folded.append(plain)
        offsets.extend([position] * len(plain))
    return "".join(folded), offsets
