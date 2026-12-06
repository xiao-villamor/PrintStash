"""The shared rule for when a scan may treat absence as deletion."""

from __future__ import annotations

import pytest

from app.modules.sources.absence_guard import (
    AbsenceEvidence,
    AbsenceVerdict,
    judge_absences,
    removal_limit,
)


class TestRemovalLimit:
    @pytest.mark.parametrize(
        ("indexed", "limit"),
        [
            pytest.param(0, 5, id="empty-source-floor"),
            pytest.param(4, 5, id="tiny-source-floor"),
            pytest.param(599, 5, id="just-below-six"),
            pytest.param(600, 6, id="one-percent"),
            pytest.param(2_499, 24, id="just-below-cap"),
            pytest.param(2_500, 25, id="at-cap"),
            pytest.param(100_000, 25, id="large-source-cap"),
        ],
    )
    def test_limit_is_one_percent_clamped_from_five_to_twenty_five(
        self, indexed: int, limit: int
    ) -> None:
        assert removal_limit(indexed) == limit


class TestJudgeAbsences:
    @pytest.mark.parametrize(
        ("indexed", "absent", "verdict"),
        [
            pytest.param(0, 0, AbsenceVerdict.APPLY, id="nothing-indexed"),
            pytest.param(10, 0, AbsenceVerdict.APPLY, id="nothing-absent"),
            pytest.param(10, 5, AbsenceVerdict.APPLY, id="at-floor"),
            pytest.param(10, 6, AbsenceVerdict.BLOCK, id="above-floor"),
            pytest.param(1_000, 10, AbsenceVerdict.APPLY, id="at-one-percent"),
            pytest.param(1_000, 11, AbsenceVerdict.BLOCK, id="above-one-percent"),
            pytest.param(50_000, 25, AbsenceVerdict.APPLY, id="at-cap"),
            pytest.param(50_000, 26, AbsenceVerdict.BLOCK, id="above-cap"),
            pytest.param(3, 2, AbsenceVerdict.APPLY, id="tiny-source-partial"),
            pytest.param(3, 3, AbsenceVerdict.BLOCK, id="tiny-source-emptied"),
            pytest.param(1, 1, AbsenceVerdict.BLOCK, id="single-file-emptied"),
        ],
    )
    def test_unapproved_absences(
        self, indexed: int, absent: int, verdict: AbsenceVerdict
    ) -> None:
        assert judge_absences(AbsenceEvidence(indexed, absent)) is verdict

    @pytest.mark.parametrize(
        ("absent", "approved", "verdict"),
        [
            pytest.param(40, 40, AbsenceVerdict.APPLY, id="exactly-approved"),
            pytest.param(30, 40, AbsenceVerdict.APPLY, id="fewer-than-approved"),
            pytest.param(41, 40, AbsenceVerdict.BLOCK, id="more-than-approved"),
            pytest.param(100, 100, AbsenceVerdict.APPLY, id="approved-emptying"),
        ],
    )
    def test_approval_authorises_at_most_its_count(
        self, absent: int, approved: int, verdict: AbsenceVerdict
    ) -> None:
        evidence = AbsenceEvidence(indexed=100, absent=absent)

        assert judge_absences(evidence, approved=approved) is verdict

    @pytest.mark.parametrize(
        ("indexed", "absent", "error"),
        [
            pytest.param(-1, 0, "absence_evidence_negative", id="negative-indexed"),
            pytest.param(1, -1, "absence_evidence_negative", id="negative-absent"),
            pytest.param(1, 2, "absence_evidence_exceeds_indexed", id="impossible"),
        ],
    )
    def test_impossible_evidence_is_rejected(
        self, indexed: int, absent: int, error: str
    ) -> None:
        with pytest.raises(ValueError, match=error):
            AbsenceEvidence(indexed, absent)
