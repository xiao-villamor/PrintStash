"""``print_statistics`` turns the prints of one window into the Statistics panels.

Every panel is a different grouping of the same rows, so a mistake is a
plausible number in one card while the others stay right: a print counted on
both sides of a month, an unknown cost read as free, a trashed Model still
ranked. These tests pin what each panel answers at the edges of the window, with
values nobody recorded, and once rows leave the live library.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.core.time import utcnow
from app.db.models import FailureCategory, FileType, PrintJobState, PrintVerdict
from app.modules.library.model_views.statistics import (
    StatsWindow,
    print_statistics,
    printer_print_history_jobs,
    stats_window,
)
from app.modules.printing.failure_categories import set_failure_category

START = datetime(2026, 3, 1, tzinfo=UTC)
END = datetime(2026, 4, 1, tzinfo=UTC)
MARCH = StatsWindow("custom", START, END)
MIDDLE = datetime(2026, 3, 15, 12, tzinfo=UTC)
TICK = timedelta(microseconds=1)
MADRID_SUMMER = timezone(timedelta(hours=2))


@pytest.fixture
def make_finished_print(make_model, make_file, make_print_job):
    """One completed print in the middle of March, on its own Model by default."""

    def make(*, model=None, material=None, brand=None, estimate=None, **overrides):
        file = make_file(
            model or make_model(),
            file_type=FileType.GCODE,
            metadata={
                "material_type": material,
                "material_brand": brand,
                "estimated_time_s": estimate,
            },
        )
        overrides.setdefault("state", PrintJobState.COMPLETED)
        overrides.setdefault("finished_at", MIDDLE)
        return make_print_job(file, **overrides)

    return make


class TestPrintStatisticsWindow:
    def test_answers_every_panel_of_an_empty_window(self, db_session) -> None:
        assert print_statistics(db_session, MARCH).model_dump() == {
            "period": "custom",
            "start_at": START,
            "end_at": END,
            "total_prints": 0,
            "total_cost": None,
            "total_filament_g": None,
            "avg_filament_g": None,
            "total_print_time_s": 0,
            "top_collections": [],
            "top_filaments": [],
            "top_models": [],
            "top_printers": [],
            "cost_over_time": [],
            "outcomes": {"failed": 0, "cancelled": 0},
            "left_out": [],
            "prints_without_model": 0,
            "printer_failures": [],
            "printer_filaments": [],
            "data_coverage": {
                "recorded_time": 0,
                "slicer_time": 0,
                "recorded_filament": 0,
                "slicer_filament": 0,
                "known_cost": 0,
            },
        }

    @pytest.mark.parametrize(
        ("finished_at", "counted"),
        [
            pytest.param(START - TICK, 0, id="just-before-the-start"),
            pytest.param(START, 1, id="at-the-start"),
            pytest.param(END - TICK, 1, id="just-before-the-end"),
            pytest.param(END, 0, id="at-the-end"),
        ],
    )
    def test_counts_a_print_from_the_start_until_the_end(
        self, db_session, make_finished_print, finished_at, counted
    ) -> None:
        make_finished_print(finished_at=finished_at)

        assert print_statistics(db_session, MARCH).total_prints == counted

    @pytest.mark.parametrize(
        ("finished_at", "counted"),
        [
            pytest.param(datetime(2026, 2, 28, 21, 59, tzinfo=UTC), 0, id="february"),
            pytest.param(datetime(2026, 2, 28, 22, 0, tzinfo=UTC), 1, id="march"),
        ],
    )
    def test_reads_bounds_in_the_time_zone_they_were_given(
        self, db_session, make_finished_print, finished_at, counted
    ) -> None:
        make_finished_print(finished_at=finished_at)
        local_month = stats_window(
            "30d",
            datetime(2026, 3, 1, tzinfo=MADRID_SUMMER),
            datetime(2026, 4, 1, tzinfo=MADRID_SUMMER),
        )

        assert print_statistics(db_session, local_month).total_prints == counted

    def test_dates_each_bucket_in_utc(self, db_session, make_finished_print) -> None:
        """23:30 on the 15th in UTC is already the 16th in the caller's zone."""
        make_finished_print(finished_at=datetime(2026, 3, 15, 23, 30, tzinfo=UTC))
        local_month = stats_window(
            "30d", START.astimezone(MADRID_SUMMER), END.astimezone(MADRID_SUMMER)
        )

        buckets = print_statistics(db_session, local_month).cost_over_time

        assert [row.bucket for row in buckets] == ["2026-03-15"]

    @pytest.mark.parametrize(
        ("start_at", "bucket"),
        [
            pytest.param(END - timedelta(days=90), "2026-03-15", id="ninety-days"),
            pytest.param(
                END - timedelta(days=90, hours=1),
                "2026-03-15",
                id="ninety-local-days-as-clocks-go-back",
            ),
            pytest.param(
                END - timedelta(days=90, hours=1) - TICK, "2026-03", id="longer"
            ),
            pytest.param(None, "2026-03", id="all-history"),
        ],
    )
    def test_buckets_by_month_past_ninety_days(
        self, db_session, make_finished_print, start_at, bucket
    ) -> None:
        make_finished_print()

        buckets = print_statistics(
            db_session, StatsWindow("custom", start_at, END)
        ).cost_over_time

        assert [row.bucket for row in buckets] == [bucket]

    def test_orders_the_buckets_by_date(self, db_session, make_finished_print) -> None:
        for day in (20, 3, 11):
            make_finished_print(finished_at=datetime(2026, 3, day, tzinfo=UTC))

        buckets = print_statistics(db_session, MARCH).cost_over_time

        assert [row.bucket for row in buckets] == [
            "2026-03-03",
            "2026-03-11",
            "2026-03-20",
        ]


class TestPrintStatisticsScope:
    @pytest.mark.parametrize("trashed", ["job", "file", "model", "collection"])
    def test_excludes_a_print_whose_library_rows_are_trashed(
        self,
        db_session,
        make_collection,
        make_model,
        make_file,
        make_print_job,
        trashed,
    ) -> None:
        collection = make_collection(trashed=trashed == "collection")
        model = make_model(collection=collection, trashed=trashed == "model")
        file = make_file(model, file_type=FileType.GCODE, trashed=trashed == "file")
        make_print_job(
            file,
            state=PrintJobState.COMPLETED,
            finished_at=MIDDLE,
            deleted_at=utcnow() if trashed == "job" else None,
        )

        assert print_statistics(db_session, MARCH).total_prints == 0

    def test_excludes_the_prints_of_a_removed_printer(
        self, db_session, make_printer, make_finished_print
    ) -> None:
        make_finished_print(printer=make_printer(trashed=True))

        assert print_statistics(db_session, MARCH).total_prints == 0


class TestPrintStatisticsUnknownValues:
    def test_keeps_unknown_apart_from_zero_in_every_panel(
        self, db_session, make_printer, make_finished_print
    ) -> None:
        printer = make_printer("Bench")
        make_finished_print(printer=printer)

        result = print_statistics(db_session, MARCH)

        assert result.model_dump(
            include={
                "total_cost": True,
                "total_filament_g": True,
                "avg_filament_g": True,
                "total_print_time_s": True,
                "top_collections": {0: {"total_cost"}},
                "top_filaments": {0: {"total_g", "total_cost", "material_type"}},
                "top_models": {0: {"total_g"}},
                "top_printers": {0: {"print_count", "print_time_s"}},
                "cost_over_time": {0: {"cost", "filament_g"}},
                "printer_filaments": True,
            }
        ) == {
            "total_cost": None,
            "total_filament_g": None,
            "avg_filament_g": None,
            "total_print_time_s": 0,
            "top_collections": [{"total_cost": None}],
            "top_filaments": [
                {"material_type": None, "total_g": None, "total_cost": None}
            ],
            "top_models": [{"total_g": None}],
            "top_printers": [{"print_count": 1, "print_time_s": 0}],
            "cost_over_time": [{"cost": None, "filament_g": None}],
            "printer_filaments": [],
        }

    def test_reports_a_free_print_as_zero(
        self, db_session, make_finished_print
    ) -> None:
        make_finished_print(cost=0, filament_g_effective=0)

        result = print_statistics(db_session, MARCH)

        assert (result.total_cost, result.total_filament_g) == (0, 0)
        assert [(row.cost, row.filament_g) for row in result.cost_over_time] == [(0, 0)]

    def test_averages_filament_over_the_prints_that_recorded_it(
        self, db_session, make_finished_print
    ) -> None:
        for grams in (10, 20, None):
            make_finished_print(filament_g_effective=grams)

        result = print_statistics(db_session, MARCH)

        assert (result.total_prints, result.avg_filament_g) == (3, 15)

    def test_prefers_the_recorded_duration_to_the_estimate(
        self, db_session, make_printer, make_finished_print
    ) -> None:
        printer = make_printer()
        make_finished_print(printer=printer, actual_duration_s=0, estimate=600)
        make_finished_print(printer=printer, estimate=40)

        result = print_statistics(db_session, MARCH)

        assert result.total_print_time_s == 40
        assert [row.print_time_s for row in result.top_printers] == [40]

    @pytest.mark.parametrize(
        ("started_at", "seconds", "recorded"),
        [
            pytest.param(MIDDLE - timedelta(seconds=38), 38, 1, id="observed"),
            pytest.param(
                MIDDLE - timedelta(milliseconds=400), 0, 1, id="under-a-second"
            ),
            pytest.param(None, 120, 0, id="no-start"),
            pytest.param(MIDDLE, 120, 0, id="instant"),
            pytest.param(MIDDLE + timedelta(seconds=1), 120, 0, id="reversed"),
        ],
    )
    def test_prefers_an_observed_duration_to_the_estimate(
        self, db_session, make_finished_print, started_at, seconds, recorded
    ) -> None:
        make_finished_print(started_at=started_at, estimate=120)

        result = print_statistics(db_session, MARCH)

        assert result.total_print_time_s == seconds
        assert result.data_coverage.recorded_time == recorded
        assert result.data_coverage.slicer_time == 1 - recorded

    @pytest.mark.parametrize("unknown", ["start_time_known", "finish_time_known"])
    def test_estimates_a_print_whose_start_or_end_is_not_known(
        self, db_session, make_finished_print, unknown
    ) -> None:
        make_finished_print(
            started_at=MIDDLE - timedelta(hours=48), estimate=120, **{unknown: False}
        )

        result = print_statistics(db_session, MARCH)

        assert result.total_print_time_s == 120
        assert result.data_coverage.recorded_time == 0


class TestPrintStatisticsRankings:
    def test_ranks_the_ten_busiest_of_each_kind(
        self, db_session, make_collection, make_model, make_printer, make_finished_print
    ) -> None:
        for index in range(11):
            model = make_model(
                f"Model {index}", collection=make_collection(f"Shelf {index}")
            )
            printer = make_printer(f"Printer {index}")
            for _ in range(1 if index == 0 else 2):
                make_finished_print(
                    model=model,
                    printer=printer,
                    material=f"M{index}",
                    actual_duration_s=10,
                    filament_g_effective=5,
                )

        result = print_statistics(db_session, MARCH)

        ranked = range(1, 11)
        assert [row.name for row in result.top_collections] == [
            f"Shelf {index}" for index in ranked
        ]
        assert [row.name for row in result.top_models] == [
            f"Model {index}" for index in ranked
        ]
        assert [row.name for row in result.top_printers] == [
            f"Printer {index}" for index in ranked
        ]
        assert [row.material_type for row in result.top_filaments] == [
            f"M{index}" for index in ranked
        ]
        assert [row.printer_name for row in result.printer_filaments] == [
            f"Printer {index}" for index in ranked
        ]

    def test_separates_filaments_by_brand(
        self, db_session, make_finished_print
    ) -> None:
        for brand, grams, cost in (
            ("Acme", 1.004, 0.12344),
            ("Acme", 2, 1),
            (None, 4, 2),
        ):
            make_finished_print(
                material="PLA", brand=brand, filament_g_effective=grams, cost=cost
            )

        rows = print_statistics(db_session, MARCH).top_filaments

        assert [
            (row.material_brand, row.print_count, row.total_g, row.total_cost)
            for row in rows
        ] == [("Acme", 2, 3.0, 1.1234), (None, 1, 4, 2)]

    def test_names_prints_without_a_registered_printer_together(
        self, db_session, make_finished_print
    ) -> None:
        for name in ("Workshop", "Garage"):
            make_finished_print(printer_name=name, filament_g_effective=5)

        result = print_statistics(db_session, MARCH)

        assert [(row.name, row.print_count) for row in result.top_printers] == [
            ("Unassigned / manual", 2)
        ]
        assert [row.printer_name for row in result.printer_filaments] == [
            "Workshop",
            "Garage",
        ]

    def test_orders_equal_failures_by_printer(
        self, db_session, make_printer, make_finished_print
    ) -> None:
        first, second = make_printer("Zeta"), make_printer("Alpha")
        failed = PrintJobState.FAILED
        make_finished_print(printer=second, state=failed)
        make_finished_print(printer=first, state=failed)
        make_finished_print(state=failed)
        make_finished_print(printer_name="Workshop", state=failed)
        for _ in range(2):
            make_finished_print(printer=second, state=failed)
        make_finished_print(printer=make_printer("Reliable"))

        rows = print_statistics(db_session, MARCH).printer_failures

        assert [(row.name, row.failed) for row in rows] == [
            ("Alpha", 3),
            ("Workshop", 1),
            (None, 1),
            ("Zeta", 1),
        ]

    def test_leaves_unfinished_outcomes_out_of_the_totals(
        self, db_session, make_finished_print
    ) -> None:
        for state in (PrintJobState.FAILED, PrintJobState.CANCELLED):
            make_finished_print(
                state=state, cost=9, filament_g_effective=9, actual_duration_s=9
            )

        result = print_statistics(db_session, MARCH)

        assert (
            result.total_prints,
            result.total_cost,
            result.total_filament_g,
            result.total_print_time_s,
            result.top_models,
        ) == (0, None, None, 0, [])


class TestPrintVerdicts:
    def test_a_print_marked_bad_counts_as_failed(
        self, db_session, make_printer, make_finished_print, make_print_review
    ) -> None:
        printer = make_printer("Voron")
        make_finished_print(printer=printer, cost=2)
        make_print_review(make_finished_print(printer=printer, cost=3))

        result = print_statistics(db_session, MARCH)

        assert (result.total_prints, result.total_cost) == (1, 2)
        assert result.outcomes.failed == 1
        assert [(row.name, row.failed) for row in result.printer_failures] == [
            ("Voron", 1)
        ]

    def test_a_print_marked_good_changes_nothing(
        self, db_session, make_finished_print, make_print_review
    ) -> None:
        job = make_finished_print(cost=2, filament_g_effective=5)
        before = print_statistics(db_session, MARCH)

        make_print_review(job, verdict=PrintVerdict.GOOD)

        assert print_statistics(db_session, MARCH) == before

    def test_a_stopped_print_counts_once_as_its_verdict(
        self, db_session, make_finished_print, make_print_review
    ) -> None:
        make_finished_print(state=PrintJobState.CANCELLED)
        make_print_review(make_finished_print(state=PrintJobState.CANCELLED))
        make_print_review(
            make_finished_print(state=PrintJobState.CANCELLED),
            verdict=PrintVerdict.GOOD,
        )

        result = print_statistics(db_session, MARCH)

        assert (
            result.total_prints,
            result.outcomes.failed,
            result.outcomes.cancelled,
        ) == (1, 1, 1)

    def test_a_failed_print_that_came_out_well_is_no_failure(
        self, db_session, make_finished_print, make_print_review
    ) -> None:
        make_finished_print(state=PrintJobState.FAILED)
        make_print_review(
            make_finished_print(state=PrintJobState.FAILED), verdict=PrintVerdict.GOOD
        )

        result = print_statistics(db_session, MARCH)

        assert (result.total_prints, result.outcomes.failed) == (1, 1)


class TestPrinterPrintHistoryJobs:
    @pytest.mark.parametrize("error", ["provider_error", None])
    def test_carries_the_recorded_reason_of_a_failed_print(
        self, db_session, make_printer, make_finished_print, error
    ) -> None:
        printer = make_printer()
        make_finished_print(
            printer=printer,
            state=PrintJobState.FAILED,
            started_at=datetime(2026, 3, 2),
            error=error,
        )

        [row] = printer_print_history_jobs(
            db_session,
            printer.id,
            MARCH,
            limit=10,
            offset=0,
            state=None,
            revision=None,
        ).items

        assert row.error == error

    @pytest.mark.parametrize(
        ("review", "cause"),
        [
            (None, FailureCategory.CLOG),
            ({"verdict": PrintVerdict.BAD}, FailureCategory.CLOG),
            (
                {
                    "verdict": PrintVerdict.BAD,
                    "failure_category": FailureCategory.ADHESION,
                },
                FailureCategory.ADHESION,
            ),
            ({"verdict": PrintVerdict.GOOD}, None),
        ],
        ids=["unanswered", "bad", "bad-with-a-cause", "good"],
    )
    def test_the_answer_decides_why_a_print_failed(
        self,
        db_session,
        make_printer,
        make_finished_print,
        make_print_review,
        review,
        cause,
    ) -> None:
        printer = make_printer()
        job = make_finished_print(
            printer=printer, state=PrintJobState.FAILED, started_at=datetime(2026, 3, 2)
        )
        set_failure_category(db_session, job.id, FailureCategory.CLOG)
        db_session.commit()
        if review is not None:
            make_print_review(job, **review)

        [row] = printer_print_history_jobs(
            db_session,
            printer.id,
            MARCH,
            limit=10,
            offset=0,
            state=None,
            revision=None,
        ).items

        assert row.failure_category is cause

    @pytest.mark.parametrize(
        "reported", [PrintJobState.COMPLETED, PrintJobState.CANCELLED]
    )
    def test_lists_a_print_marked_bad_under_failed(
        self,
        db_session,
        make_printer,
        make_finished_print,
        make_print_review,
        reported,
    ) -> None:
        printer = make_printer()
        make_finished_print(printer=printer)
        bad = make_finished_print(
            printer=printer, state=reported, started_at=datetime(2026, 3, 2)
        )
        make_print_review(bad, failure_category=FailureCategory.ADHESION)

        [row] = printer_print_history_jobs(
            db_session,
            printer.id,
            MARCH,
            limit=10,
            offset=0,
            state="failed",
            revision=None,
        ).items

        assert (row.id, row.state) == (bad.id, reported)
        assert row.review is not None
        assert row.review.failure_category is FailureCategory.ADHESION
        assert row.failure_category is FailureCategory.ADHESION

    def test_pages_tied_jobs_within_one_printer_window(
        self, db_session, make_printer, make_finished_print
    ) -> None:
        printer = make_printer()
        first = make_finished_print(printer=printer, finished_at=START)
        second = make_finished_print(printer=printer, finished_at=START)
        make_finished_print(printer=make_printer(), finished_at=MIDDLE)
        make_finished_print(printer=printer, finished_at=END)
        make_finished_print(printer=printer, finished_at=START - TICK)

        def page(offset: int):
            return printer_print_history_jobs(
                db_session,
                printer.id,
                MARCH,
                limit=1,
                offset=offset,
                state=None,
                revision=None,
            )

        newest, oldest, empty = page(0), page(1), page(2)
        assert [job.id for job in newest.items] == [second.id]
        assert newest.has_more
        assert [job.id for job in oldest.items] == [first.id]
        assert not oldest.has_more
        assert empty.items == []
        assert not empty.has_more
