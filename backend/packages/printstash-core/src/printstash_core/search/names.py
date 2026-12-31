"""Bounded name spelling helpers; descriptive similarity remains a separate signal."""

from dataclasses import dataclass
from string import ascii_lowercase, digits

MIN_CORRECTED_CHARS = 5
LEADING_CHARS = 2


def one_edit_apart(left: str, right: str) -> bool:
    """Accept exactly one insertion, deletion, substitution or adjacent swap."""
    if left == right or abs(len(left) - len(right)) > 1:
        return False
    if len(left) > len(right):
        left, right = right, left
    at = next(
        (i for i, (a, b) in enumerate(zip(left, right, strict=False)) if a != b),
        len(left),
    )
    if len(left) < len(right):
        return left[at:] == right[at + 1 :]
    return left[at + 1 :] == right[at + 1 :] or (
        at + 1 < len(left)
        and left[at] == right[at + 1]
        and left[at + 1] == right[at]
        and left[at + 2 :] == right[at + 2 :]
    )


@dataclass(frozen=True)
class Gap:
    """A spelling with one character left open between two known parts."""

    prefix: str
    suffix: str


@dataclass(frozen=True)
class NearbySpellings:
    words: tuple[str, ...]
    gaps: tuple[Gap, ...]


def nearby_spellings(token: str) -> NearbySpellings:
    """Describe the token and every accepted single edit as vocabulary probes.

    An edit to the first two characters accepts Latin letters, digits and the
    token's own characters, so each result is a whole word. A later edit accepts
    any character and stays open as a gap.
    """
    if len(token) < MIN_CORRECTED_CHARS:
        raise ValueError("search_spelling_token_too_short")
    words = {token}
    words.update(token[:at] + token[at + 1 :] for at in range(len(token)))
    words.update(
        token[:at] + token[at + 1] + token[at] + token[at + 2 :]
        for at in range(len(token) - 1)
    )
    for char in {*ascii_lowercase, *digits, *token}:
        for at in range(LEADING_CHARS):
            words.add(token[:at] + char + token[at + 1 :])
            words.add(token[:at] + char + token[at:])
    substitutions = (
        Gap(token[:at], token[at + 1 :]) for at in range(LEADING_CHARS, len(token))
    )
    insertions = (
        Gap(token[:at], token[at:]) for at in range(LEADING_CHARS, len(token) + 1)
    )
    return NearbySpellings(tuple(sorted(words)), (*substitutions, *insertions))
