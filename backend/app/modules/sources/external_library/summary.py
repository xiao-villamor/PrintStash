"""What one scan did, as its library and its Job record it."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from app.db.models import ExternalLibraryScanStatus

MISSING_SAMPLE = 20
"""Source keys a blocked scan keeps so an administrator can see what is missing."""


@dataclass
class ScanSummary:
    """Counts and failures of one scan.

    ``archives`` counts the archive files listed. ``archive_skips`` and its
    sample describe the parts of archives that were not read, as the archives
    are now. ``pending_removals`` is set when the absence guard blocked: how
    many removals the scan proposes, with ``missing_sample`` of their keys.
    """

    added: int = 0
    updated: int = 0
    removed: int = 0
    skipped: int = 0
    moved: int = 0
    archives: int = 0
    archive_skips: dict[str, int] = field(default_factory=dict)
    archive_skip_sample: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    error: str | None = None
    aborted: bool = False
    pending_removals: int | None = None
    missing_sample: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return asdict(self)

    @property
    def status(self) -> ExternalLibraryScanStatus:
        """How the library shows the scan.

        A completed scan with per-file failures is PARTIAL, so a green status
        never hides a persistent error.
        """
        if self.aborted:
            return ExternalLibraryScanStatus.ERROR
        if self.errors:
            return ExternalLibraryScanStatus.PARTIAL
        return ExternalLibraryScanStatus.OK

    def block_removals(self, missing_keys: list[str], *, pending: int) -> None:
        """Record a removal proposal the absence guard refused to apply."""
        self.error = "mass_removal_blocked"
        self.aborted = True
        self.pending_removals = pending
        self.missing_sample = sorted(missing_keys)[:MISSING_SAMPLE]
