"""Rules for the ancestry of a Model's Design Versions.

A Design Version is an immutable state of one Model's design. Its parents are
earlier versions of the same Model, recorded once when the version is created
and never rewritten, so the history is an append-only directed acyclic graph.
The first version has no parents; every later version names at least one.
Persistence adapters resolve the Model's existing versions and pass them in;
this module decides only whether the requested ancestry is valid.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

# Combining a handful of designs is the realistic upper end; a bound keeps one
# request from writing an unbounded edge list.
MAX_PARENTS = 8


class DesignHistoryError(ValueError):
    """Stable business error, translated to the transport's error vocabulary."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def validate_parents(
    existing: Mapping[int, int], requested: Sequence[int]
) -> tuple[int, ...]:
    """Return the ordered parent ids of a new version, or refuse them.

    ``existing`` maps each version id of the Model to its number. ``requested``
    keeps the caller's order, which is the order the edges are recorded in.
    Every existing version precedes the new one, so any member is an earlier
    version and no requested edge can close a cycle.
    """
    if not existing:
        if requested:
            raise DesignHistoryError("design_version_parent_not_found")
        return ()
    if not requested:
        raise DesignHistoryError("design_version_parents_required")
    if len(requested) > MAX_PARENTS:
        raise DesignHistoryError("design_version_parents_limit")
    if len(set(requested)) != len(requested):
        raise DesignHistoryError("design_version_parent_duplicate")
    if any(parent not in existing for parent in requested):
        raise DesignHistoryError("design_version_parent_not_found")
    return tuple(requested)
