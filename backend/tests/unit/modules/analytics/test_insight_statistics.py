"""Duration alerts require comparable peers, adequate evidence and material drift."""

import pytest

from app.db.models.analytics import InsightDirection
from app.modules.analytics.insight_statistics import (
    DurationCohort,
    DurationCounts,
    PrinterCohort,
    detect_duration_drift,
    fisher_tail,
    wilson_interval,
)


class TestDurationDrift:
    @pytest.mark.parametrize(
        ("factor", "slower", "faster", "direction"),
        [(1.2, 35, 0, InsightDirection.SLOWER), (0.8, 0, 35, InsightDirection.FASTER)],
    )
    def test_detects_directional_drift_against_the_other_printer(
        self, factor, slower, faster, direction
    ):
        target = DurationCohort(
            PrinterCohort(1, 1, "OrcaSlicer"),
            DurationCounts(40, slower, faster),
            factor,
        )
        peer = DurationCohort(
            PrinterCohort(2, 1, "OrcaSlicer"), DurationCounts(40, 1, 1), 1.0
        )
        excluded = DurationCohort(
            PrinterCohort(3, 2, "OrcaSlicer"), DurationCounts(80, 80, 0), 1.2
        )

        [finding] = detect_duration_drift([target, peer, excluded])

        assert (finding.subject, finding.direction) == (target.subject, direction)
        assert (
            finding.n,
            finding.flagged,
            finding.reference_n,
            finding.reference_flagged,
        ) == (40, 35, 40, 1)
        assert finding.duration_factor == factor
        assert finding.q_value < 0.05

    @pytest.mark.parametrize(
        ("peer", "counts", "factor"),
        [
            (PrinterCohort(2, 1, "PrusaSlicer"), DurationCounts(40, 0, 0), 1.0),
            (PrinterCohort(2, 1, "OrcaSlicer"), DurationCounts(29, 0, 0), 1.0),
            (PrinterCohort(2, 1, "OrcaSlicer"), DurationCounts(40, 40, 0), 1.2),
        ],
        ids=["incomparable-slicer", "insufficient-reference", "same-drift"],
    )
    def test_suppresses_unsupported_findings(self, peer, counts, factor):
        target = DurationCohort(
            PrinterCohort(1, 1, "OrcaSlicer"), DurationCounts(40, 40, 0), 1.2
        )

        assert (
            detect_duration_drift([target, DurationCohort(peer, counts, factor)]) == []
        )

    def test_requires_a_material_rate_gap(self):
        target = DurationCohort(
            PrinterCohort(1, 1, "OrcaSlicer"), DurationCounts(1000, 600, 0), 1.2
        )
        peer = DurationCohort(
            PrinterCohort(2, 1, "OrcaSlicer"), DurationCounts(1000, 500, 0), 1.2
        )

        assert detect_duration_drift([target, peer]) == []

    def test_corrects_for_both_directions_across_the_family(self):
        target = DurationCohort(
            PrinterCohort(1, 1, "OrcaSlicer"), DurationCounts(40, 20, 0), 1.15
        )
        peer = DurationCohort(
            PrinterCohort(2, 1, "OrcaSlicer"), DurationCounts(40, 10, 0), 1.0
        )
        assert fisher_tail(20, 40, 10, 40) < 0.05

        assert detect_duration_drift([target, peer]) == []


class TestEvidence:
    def test_wilson_matches_the_rate_interval_at_zero(self):
        assert wilson_interval(0, 30) == pytest.approx((0, 0.11351339317396876))

    def test_fisher_matches_the_exact_right_tail(self):
        assert fisher_tail(2, 2, 0, 2) == pytest.approx(1 / 6)

    def test_fisher_handles_large_equal_proportions(self):
        assert fisher_tail(5000, 10000, 5000, 10000) == pytest.approx(
            0.5056416843, rel=1e-8
        )

    def test_seeded_null_discoveries_stay_below_five_percent(self):
        from random import Random

        rng = Random(50)
        false_discoveries = 0
        for _ in range(500):
            cohorts = [
                DurationCohort(
                    PrinterCohort(printer, 1, "OrcaSlicer"),
                    DurationCounts(40, rng.binomialvariate(40, 0.6), 0),
                    1.16,
                )
                for printer in range(1, 5)
            ]
            false_discoveries += bool(detect_duration_drift(cohorts))

        assert false_discoveries <= 25
