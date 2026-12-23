"""What a complete listing lets a scan conclude is gone."""

from __future__ import annotations

import pytest

from app.modules.sources.absence_guard import AbsenceVerdict
from app.modules.sources.archived_models import IndexedArchive
from app.modules.sources.external_library.retirement import RetirementProposal
from app.modules.sources.external_library.summary import ScanSummary


def _proposal(
    *,
    files: int = 0,
    missing: int = 0,
    archives: tuple[str, ...] = (),
    present: tuple[str, ...] = (),
    indexing: bool = True,
) -> RetirementProposal:
    return RetirementProposal.compare(
        indexed_files=files,
        missing_files=missing,
        archives={key: IndexedArchive(size=1) for key in archives},
        present_archives=present,
        indexing=indexing,
    )


class TestRetirementProposal:
    def test_a_vanished_archive_is_one_absence_beside_the_files(self) -> None:
        proposal = _proposal(
            files=10, missing=2, archives=("a.zip", "b.zip"), present=("a.zip",)
        )

        assert proposal.gone_archives == ("b.zip",)
        assert proposal.absences == 3

    def test_a_source_that_stopped_indexing_has_no_absent_archive(self) -> None:
        proposal = _proposal(archives=("a.zip", "b.zip"), indexing=False)

        assert proposal.absences == 0
        assert proposal.verdict(approved=None) is AbsenceVerdict.APPLY

    @pytest.mark.parametrize(
        ("archives", "present", "verdict"),
        [
            pytest.param(("a.zip",), (), AbsenceVerdict.BLOCK, id="empties-the-source"),
            pytest.param(
                ("a.zip", "b.zip"), ("b.zip",), AbsenceVerdict.APPLY, id="one-remains"
            ),
        ],
    )
    def test_archives_count_towards_an_emptied_source(
        self, archives, present, verdict: AbsenceVerdict
    ) -> None:
        proposal = _proposal(files=1, missing=1, archives=archives, present=present)

        assert proposal.verdict(approved=None) is verdict

    def test_an_approval_covers_files_together_with_archives(self) -> None:
        proposal = _proposal(files=2, missing=2, archives=("a.zip",))

        assert proposal.verdict(approved=2) is AbsenceVerdict.BLOCK
        assert proposal.verdict(approved=3) is AbsenceVerdict.APPLY

    def test_a_blocked_proposal_counts_more_than_its_sample(self) -> None:
        proposal = _proposal(files=30, missing=30, archives=("z.zip",))
        summary = ScanSummary()

        proposal.block(summary, ["b.stl", "a.stl"])

        assert summary.pending_removals == 31
        assert summary.missing_sample == ["a.stl", "b.stl", "z.zip"]
        assert (summary.error, summary.aborted) == ("mass_removal_blocked", True)
