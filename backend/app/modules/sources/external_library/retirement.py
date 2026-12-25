"""What a scan may conclude is gone, and how it removes it.

Concluding "gone" by mistake retires Models, so mounted and remote scans share
this one path from the evidence to the removals. A scan reaches it only with a
complete listing: a mounted walk that raised, or a remote epoch with pages
left, has no evidence of absence.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass

from sqlmodel import Session

from app.db.models import File

from .. import archived_models
from ..absence_guard import AbsenceEvidence, AbsenceVerdict, judge_absences
from ..linked_files import remove_linked_file
from .summary import ScanSummary


@dataclass(frozen=True)
class RetirementProposal:
    """What a complete listing did not hold, of what the catalog indexes.

    An archive gone from the source is one absence, however many Models it
    held. A source that no longer indexes archives has none absent: their
    Models all go, by the administrator's choice rather than on evidence.
    """

    indexed_files: int
    missing_files: int
    archives: frozenset[str]
    gone_archives: tuple[str, ...]
    indexing: bool

    @classmethod
    def compare(
        cls,
        *,
        indexed_files: int,
        missing_files: int,
        archives: Collection[str],
        present_archives: Collection[str],
        indexing: bool,
    ) -> RetirementProposal:
        """Judge the indexed *archives* against the ones listed, or moved."""
        gone = (
            tuple(sorted(key for key in archives if key not in present_archives))
            if indexing
            else ()
        )
        return cls(indexed_files, missing_files, frozenset(archives), gone, indexing)

    @property
    def absences(self) -> int:
        return self.missing_files + len(self.gone_archives)

    def verdict(self, *, approved: int | None) -> AbsenceVerdict:
        indexed = self.indexed_files + (len(self.archives) if self.indexing else 0)
        return judge_absences(
            AbsenceEvidence(indexed=indexed, absent=self.absences), approved=approved
        )

    def block(self, summary: ScanSummary, missing_keys: Iterable[str]) -> None:
        """Propose the removals for approval; *missing_keys* may be a sample."""
        summary.block_removals(
            [*missing_keys, *self.gone_archives], pending=self.absences
        )

    def apply(
        self,
        session: Session,
        library_id: int,
        missing: Iterable[File],
        summary: ScanSummary,
        outcome: archived_models.ArchiveOutcome,
    ) -> None:
        """Remove the missing files, and the Models of the archives that go."""
        for file_row in missing:
            remove_linked_file(session, file_row)
            summary.removed += 1
        retired = archived_models.indexed_archives(
            session,
            library_id,
            archive_keys=self.gone_archives if self.indexing else self.archives,
        )
        outcome.removed += archived_models.remove_archived(
            session,
            (row for archive in retired.values() for row in archive.files.values()),
        )


def report_archives(
    session: Session,
    library_id: int,
    summary: ScanSummary,
    outcome: archived_models.ArchiveOutcome,
    *,
    indexing: bool,
) -> None:
    """Fold what indexing archives changed, and skipped, into the summary."""
    summary.added += outcome.added
    summary.updated += outcome.updated
    summary.removed += outcome.removed
    summary.skipped += outcome.skipped
    summary.moved += outcome.moved
    if indexing:
        report = archived_models.skip_report(session, library_id)
        summary.archive_skips = report.counts
        summary.archive_skip_sample = report.sample
    else:
        archived_models.forget_index(session, library_id)
