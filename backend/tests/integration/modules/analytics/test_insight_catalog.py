"""Each statistical comparison detects a planted effect over projected facts."""

from datetime import UTC, datetime

import pytest

from app.db.models import InsightKind
from app.modules.analytics.duckdb_projection import connect
from app.modules.analytics.insight_catalog import catalog_kinds, evaluate_comparisons
from tests.factories.analytics import build_insight_projection

_END = datetime(2026, 6, 1, tzinfo=UTC)


class TestStatisticalCatalog:
    @pytest.mark.parametrize("kind", catalog_kinds())
    def test_daily_counts_reproduce_the_finding(self, tmp_path, kind):
        path = tmp_path / "analytics.duckdb"
        build_insight_projection(path, kind, "effect", end=_END)

        findings = [
            item.comparison
            for item in evaluate_comparisons(path, _END)
            if item.comparison.kind is kind
        ]

        assert findings
        for finding in findings:
            assert sum(day.n for day in finding.daily_evidence) == finding.n
            assert sum(day.flagged for day in finding.daily_evidence) == finding.flagged
            assert len({day.bucket for day in finding.daily_evidence}) == len(
                finding.daily_evidence
            )

    @pytest.mark.parametrize("kind", catalog_kinds())
    @pytest.mark.parametrize("sample_case", ["effect", "null", "small"])
    def test_detects_material_effects_only(self, tmp_path, kind, sample_case):
        path = tmp_path / "analytics.duckdb"
        build_insight_projection(path, kind, sample_case, end=_END)

        findings = [
            item
            for item in evaluate_comparisons(path, _END)
            if item.comparison.kind is kind
        ]

        assert bool(findings) == (sample_case == "effect")
        for finding in findings:
            comparison = finding.comparison
            assert (
                comparison.flagged / comparison.n
                > comparison.reference_flagged / comparison.reference_n
            )
            assert 0 <= finding.q_value <= 0.05

    def test_a_print_without_a_chamber_reading_is_not_a_cold_one(self, tmp_path):
        path = tmp_path / "analytics.duckdb"
        kind = InsightKind.TEMPERATURE_FAILURE
        build_insight_projection(path, kind, "effect", end=_END)
        with connect(path) as projection:
            projection.execute(
                "UPDATE print_job SET chamber_mean_c = NULL WHERE chamber_mean_c < 30"
            )

        kinds = {item.comparison.kind for item in evaluate_comparisons(path, _END)}

        assert kind not in kinds

    def test_keeps_the_model_family_independent_of_other_collections(self, tmp_path):
        from app.modules.analytics.insight_catalog import (
            InsightComparison,
            significant_comparisons,
        )

        visible = InsightComparison(
            InsightKind.COST_DRIFT, None, 1, "EUR", 40, 35, 40, 3
        )
        private = InsightComparison(
            InsightKind.COST_DRIFT, None, 2, "EUR", 40, 20, 40, 2
        )
        [result] = significant_comparisons([visible])

        assert result in significant_comparisons([visible, private])
