"""A ranking cuts a library-sized metric without changing which groups lead it."""

from datetime import UTC, datetime

import pytest
from sqlmodel import Session, col, delete

from app.db.models import File, Model, PrintJob, PrintJobState, User
from app.modules.analytics.duckdb_metrics import DuckDBMetricReader
from app.modules.analytics.duckdb_projection import rebuild_print_projection
from app.modules.analytics.metric_catalog import (
    METRICS,
    MetricKind,
    RankingSort,
    SortDirection,
)
from app.modules.analytics.metric_ranking import RankingCut, read_ranking
from app.modules.analytics.metric_reads import (
    MetricFilters,
    RankedRows,
    RankingTotals,
)
from tests._statements import StatementLog

_PRINTED = datetime(2026, 3, 29, tzinfo=UTC)
_ASC, _DESC = SortDirection.ASCENDING, SortDirection.DESCENDING


@pytest.fixture
def make_printed(make_model, make_file, make_print_job):
    """A Model with *prints* completed prints."""

    def make(name, prints, *, collection=None, state=PrintJobState.COMPLETED, **print):
        model = make_model(name=name, collection=collection)
        artifact = make_file(model)
        for _ in range(prints):
            make_print_job(artifact, state=state, finished_at=_PRINTED, **print)
        return model

    return make


@pytest.fixture
def rank(db_session: Session, make_user, tmp_path):
    """Publish the vault, then read one ranking as an administrator or *user*."""
    path = tmp_path / "metrics.duckdb"
    admin = make_user(superuser=True)
    published = []

    def read(
        kind: MetricKind,
        cut: RankingCut,
        *,
        user: User = admin,
        settled: bool = False,
        filters: MetricFilters = MetricFilters(),
    ) -> RankedRows:
        if not published:
            rebuild_print_projection(db_session, path)
            published.append(path)
        return read_ranking(
            DuckDBMetricReader(path),
            db_session,
            user,
            kind,
            filters,
            cut,
            settled=settled,
        )

    return read


def _subjects(ranked: RankedRows) -> list[object]:
    return [value for row in ranked.rows for value in row.keys.values()]


class TestOrderByMeasure:
    @pytest.fixture
    def collections(self, make_collection, make_printed):
        """Prints, hours and cost each put a different collection first."""
        made = [make_collection(name) for name in ("A", "B", "C", "D")]
        for collection, prints, cost, seconds in zip(
            made, (4, 3, 2, 1), (1, 9, None, 5), (3600, 1800, 36_000, 7200), strict=True
        ):
            make_printed(
                f"Model {collection.name}",
                prints,
                collection=collection,
                cost=None if cost is None else cost / prints,
                actual_duration_s=seconds // prints,
            )
        return [collection.id for collection in made]

    @pytest.mark.parametrize(
        ("sort", "direction", "leaders"),
        [
            (None, None, [0, 1]),
            (RankingSort.COMPLETED, _ASC, [3, 2]),
            (RankingSort.PRINT_HOURS, _DESC, [2, 3]),
            (RankingSort.PRINT_HOURS, _ASC, [1, 0]),
            (RankingSort.TOTAL_COST, _DESC, [1, 3]),
            (RankingSort.TOTAL_COST, _ASC, [0, 3]),
        ],
    )
    def test_sorts_before_it_cuts(self, rank, collections, sort, direction, leaders):
        ranked = rank(MetricKind.COLLECTION_TOTALS, RankingCut(2, sort, direction))

        assert _subjects(ranked) == [collections[index] for index in leaders]

    @pytest.mark.parametrize("direction", [_ASC, _DESC])
    def test_puts_an_unknown_reading_last_either_way(
        self, rank, collections, direction
    ):
        ranked = rank(
            MetricKind.COLLECTION_TOTALS,
            RankingCut(4, RankingSort.TOTAL_COST, direction),
        )

        assert _subjects(ranked)[-1] == collections[2]

    def test_describes_the_ranked_measure_of_every_group(self, rank, collections):
        ranked = rank(
            MetricKind.COLLECTION_TOTALS, RankingCut(1, RankingSort.PRINT_HOURS)
        )

        assert ranked.totals == RankingTotals(groups=4, total=10, largest=4)

    @pytest.mark.parametrize("direction", [_ASC, _DESC])
    def test_keeps_ties_in_id_order_across_the_cut(self, rank, make_printed, direction):
        models = [make_printed(name, 2) for name in ("C", "A", "B")]

        ranked = rank(
            MetricKind.TOP_MODELS, RankingCut(2, RankingSort.COMPLETED, direction)
        )

        assert _subjects(ranked) == [models[0].id, models[1].id]

    def test_counts_only_groups_that_measured_something(
        self, rank, make_collection, make_printed
    ):
        printed, failed = make_collection("Printed"), make_collection("Failed")
        make_printed("One", 1, collection=printed)
        make_printed("Two", 3, collection=failed, state=PrintJobState.FAILED)

        ranked = rank(MetricKind.COLLECTION_TOTALS, RankingCut(8))

        assert _subjects(ranked) == [printed.id]
        assert ranked.totals == RankingTotals(groups=1, total=1, largest=1)

    def test_answers_an_empty_period_with_zero_totals(self, rank, make_printed):
        make_printed("Benchy", 1)

        ranked = rank(
            MetricKind.TOP_MODELS,
            RankingCut(8),
            filters=MetricFilters(end_at=datetime(2020, 1, 1, tzinfo=UTC)),
        )

        assert ranked == RankedRows([], RankingTotals(groups=0, total=0, largest=0))


class TestOrderByName:
    @pytest.mark.parametrize(
        ("direction", "expected"),
        [(None, ["Clip v2", "Clip v9"]), (_DESC, ["Clip v10", "Clip v9"])],
    )
    def test_sorts_current_names_before_it_cuts(
        self, rank, make_printed, direction, expected
    ):
        names = {
            make_printed(name, prints).id: name
            for name, prints in (("Clip v10", 3), ("Clip v2", 1), ("Clip v9", 2))
        }

        ranked = rank(MetricKind.TOP_MODELS, RankingCut(2, RankingSort.NAME, direction))

        assert [names[id] for id in _subjects(ranked)] == expected
        assert ranked.totals == RankingTotals(groups=3, total=6, largest=3)

    def test_follows_a_rename_the_projection_has_not_seen(
        self, rank, db_session, make_printed
    ):
        first, second = make_printed("Anchor", 1), make_printed("Benchy", 1)
        cut = RankingCut(1, RankingSort.NAME)
        assert _subjects(rank(MetricKind.TOP_MODELS, cut)) == [first.id]
        first.name = "Zebra"
        db_session.commit()

        assert _subjects(rank(MetricKind.TOP_MODELS, cut)) == [second.id]

    def test_names_unprinted_models_with_a_count_of_all_of_them(
        self, rank, make_model, make_printed
    ):
        make_printed("Printed", 1)
        make_model(name="Clip v10")
        first = make_model(name="Clip v9")

        ranked = rank(MetricKind.UNPRINTED_MODELS, RankingCut(1))

        assert _subjects(ranked) == [first.id]
        assert ranked.totals == RankingTotals(groups=2, total=None, largest=None)

    def test_answers_a_fully_printed_library_with_no_groups(self, rank, make_printed):
        make_printed("Printed", 1)

        ranked = rank(MetricKind.UNPRINTED_MODELS, RankingCut(8))

        assert ranked == RankedRows(
            [], RankingTotals(groups=0, total=None, largest=None)
        )


class TestGroupsWithoutAName:
    @pytest.mark.parametrize("sort", [RankingSort.COMPLETED, RankingSort.NAME])
    def test_ranks_prints_outside_any_collection_last(
        self, rank, make_collection, make_printed, sort
    ):
        named = make_collection("Brackets")
        make_printed("Loose", 5)
        make_printed("Bracket", 1, collection=named)

        ranked = rank(MetricKind.COLLECTION_TOTALS, RankingCut(8, sort))

        assert _subjects(ranked) == [named.id, None]
        assert ranked.totals == RankingTotals(groups=2, total=6, largest=5)

    @pytest.mark.parametrize("sort", [RankingSort.COMPLETED, RankingSort.NAME])
    def test_named_models_lead_the_deleted_ones_that_outrank_them(
        self, rank, db_session, make_printed, sort
    ):
        """Deleted Models stay projected until their change is applied."""
        deleted = [make_printed(f"Deleted {index}", 3).id for index in range(5)]
        kept = make_printed("Kept", 1).id
        cut = RankingCut(2, sort)
        rank(MetricKind.TOP_MODELS, cut)
        for table, model_id in (
            (PrintJob, PrintJob.model_id),
            (File, File.model_id),
            (Model, Model.id),
        ):
            db_session.exec(delete(table).where(col(model_id).in_(deleted)))
        db_session.flush()

        ranked = rank(MetricKind.TOP_MODELS, cut)

        assert _subjects(ranked) == [kept, deleted[0]]


class TestVisibility:
    @pytest.mark.parametrize("settled", [True, False])
    @pytest.mark.parametrize("sort", [RankingSort.COMPLETED, RankingSort.NAME])
    def test_ranks_only_what_the_caller_may_see(
        self, rank, make_collection, make_printed, make_user, grant_role, sort, settled
    ):
        shared, private = make_collection("Shared"), make_collection("Private")
        seen = make_printed("Visible", 2, collection=shared)
        make_printed("Hidden", 9, collection=private)
        viewer = make_user(superuser=False)
        grant_role(viewer, shared)

        ranked = rank(
            MetricKind.TOP_MODELS, RankingCut(8, sort), user=viewer, settled=settled
        )

        assert _subjects(ranked) == [seen.id]
        assert ranked.totals == RankingTotals(groups=1, total=2, largest=2)


class TestRefusals:
    @pytest.mark.parametrize(
        ("kind", "sort", "reason"),
        [
            (MetricKind.MATERIAL_CONSUMPTION, None, "This metric has no ranking"),
            (
                MetricKind.TOP_MODELS,
                RankingSort.TOTAL_COST,
                "This metric cannot be ranked by total_cost",
            ),
            (
                MetricKind.UNPRINTED_MODELS,
                RankingSort.COMPLETED,
                "This metric cannot be ranked by completed",
            ),
        ],
    )
    def test_refuses_an_order_the_metric_lacks(self, rank, kind, sort, reason):
        with pytest.raises(ValueError, match=reason):
            rank(kind, RankingCut(8, sort))


class TestCost:
    @pytest.mark.parametrize(
        "kind", [kind for kind, metric in METRICS.items() if metric.ranking], ids=str
    )
    def test_builds_no_more_rows_as_the_library_grows(
        self, rank, make_model, make_printed, make_collection, monkeypatch, kind
    ):
        for index in range(40):
            make_model(name=f"Unprinted {index}")
            make_printed(f"Printed {index}", 1, collection=make_collection(f"C{index}"))
        fetched = []
        original = {
            name: getattr(DuckDBMetricReader, name)
            for name in ("read_first", "read_only")
        }

        def counting(name):
            def read(reader, *arguments):
                result = original[name](reader, *arguments)
                rows = result.rows if isinstance(result, RankedRows) else result
                fetched.append(len(rows))
                return result

            return read

        for name in original:
            monkeypatch.setattr(DuckDBMetricReader, name, counting(name))

        ranked = rank(kind, RankingCut(3))

        assert len(ranked.rows) == 3
        assert ranked.totals.groups == 40
        assert max(fetched) <= 4

    def test_orders_by_a_measure_in_a_fixed_number_of_statements(
        self, rank, make_printed, sql_statements: StatementLog
    ):
        for index in range(30):
            make_printed(f"Printed {index}", 1)
        rank(MetricKind.TOP_MODELS, RankingCut(3))

        with sql_statements.recording() as log:
            rank(MetricKind.TOP_MODELS, RankingCut(3))

        assert log.count == 1
        assert log.max_bound_parameters == 4
