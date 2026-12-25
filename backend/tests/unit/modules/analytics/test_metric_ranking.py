"""A ranking by name reads in the order the browser gives the same names."""

import pytest

from app.modules.analytics.metric_catalog import METRICS
from app.modules.analytics.metric_ranking import name_order_key


class TestNameOrderKey:
    @pytest.mark.parametrize(
        "ordered",
        [
            ["Clip v2", "Clip v9", "Clip v10"],
            ["part 007", "part 8", "part 08b"],
            ["benchy", "Clip", "dragon"],
            ["Ángulo", "base", "Éclair", "flange"],
            ["_draft", "(old) clip", "3D clip", "clip"],
            ["Clip", "Clip 2", "Clipboard"],
            ["", "a"],
        ],
        ids=[
            "numbers",
            "leading-zeros",
            "case",
            "accents",
            "punctuation-digits-letters",
            "prefixes",
            "empty",
        ],
    )
    def test_orders_names_as_people_read_them(self, ordered: list[str]) -> None:
        assert sorted(reversed(ordered), key=name_order_key) == ordered

    def test_treats_case_with_accents_as_the_same_name(self) -> None:
        assert name_order_key("ÉCLAIR") == name_order_key("eclair")


class TestRankedMetrics:
    def test_ranks_by_the_one_subject_that_keys_the_metric(self) -> None:
        ranked = {
            kind: definition
            for kind, definition in METRICS.items()
            if definition.ranking is not None
        }

        assert ranked
        for definition in ranked.values():
            assert definition.ranking is not None
            assert definition.keys == (definition.ranking.subject,)
            if definition.ranking.measure is not None:
                assert definition.ranking.measure in definition.outputs

    def test_ranks_every_metric_grouped_by_model_or_collection(self) -> None:
        grouped = {
            kind
            for kind, definition in METRICS.items()
            if {"model_id", "collection_id"} & set(definition.keys)
        }

        assert grouped == {
            kind for kind, definition in METRICS.items() if definition.ranking
        }
