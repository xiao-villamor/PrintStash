"""When a scan may conclude that indexed files were deleted from their source.

A scan learns about deletions only by absence: an indexed file that was not
observed. A source that is unmounted, replaced by another share or pointed at
the wrong folder presents exactly that evidence for every file it held, so
absence is applied only when it is small next to what the source holds, and
never when it would empty the source. Anything larger waits for an
administrator to approve the exact number of removals the scan proposed.

The rule is shared by mounted and remote sources and by folder scans, which
judge only the indexed files inside their folder.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

REMOVAL_FLOOR = 5
"""Removals a source of any size may apply without approval."""

REMOVAL_CAP = 25
"""The most removals a source of any size may apply without approval."""


def removal_limit(indexed: int) -> int:
    """How many absent files a scan may remove without approval."""
    return min(REMOVAL_CAP, max(REMOVAL_FLOOR, indexed // 100))


class AbsenceVerdict(str, Enum):
    """What a scan does with the indexed files it did not observe."""

    APPLY = "apply"
    """Remove them from the catalog (none, or few enough, or approved)."""
    BLOCK = "block"
    """Change nothing and propose the removals for approval."""


@dataclass(frozen=True)
class AbsenceEvidence:
    """What one complete scan saw, within its scope."""

    indexed: int
    """Live indexed files in scope before the scan."""
    absent: int
    """Indexed files in scope the scan did not observe (moves excluded)."""

    def __post_init__(self) -> None:
        if min(self.indexed, self.absent) < 0:
            raise ValueError("absence_evidence_negative")
        if self.absent > self.indexed:
            raise ValueError("absence_evidence_exceeds_indexed")


def judge_absences(
    evidence: AbsenceEvidence, *, approved: int | None = None
) -> AbsenceVerdict:
    """Decide whether a scan may remove the absent files it found.

    ``approved`` is the number of removals an administrator approved for this
    source; it authorises at most that many, so a source that lost more files
    since the approval is blocked again.
    """
    if evidence.absent == 0:
        return AbsenceVerdict.APPLY
    if approved is not None and evidence.absent <= approved:
        return AbsenceVerdict.APPLY
    if evidence.absent == evidence.indexed:
        # An empty listing is how an unmounted share looks: never empty a
        # source on absence alone, whatever its size.
        return AbsenceVerdict.BLOCK
    if evidence.absent > removal_limit(evidence.indexed):
        return AbsenceVerdict.BLOCK
    return AbsenceVerdict.APPLY
