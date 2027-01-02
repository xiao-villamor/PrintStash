"""DuckDB totals preserve the scope and recorded values of the source jobs."""

from datetime import UTC, date, datetime

import pytest

from app.db.models import File, PrinterProvider, PrintJobState, PrintVerdict
from app.db.models.types import PROVIDER_JOB_DISAPPEARED
from app.modules.analytics.monthly_prints import (
    MonthlyPrinterTotals,
    monthly_printer_totals,
)
from app.modules.library.model_views.statistics import print_statistics, stats_window
from app.modules.printing import production_attempts
from app.modules.printing.unattributed import ensure_unattributed_artifact

JANUARY = datetime(2026, 1, 31, 23, 59, tzinfo=UTC)
FEBRUARY = datetime(2026, 2, 1, tzinfo=UTC)


class TestMonthlyPrinterTotals:
    @pytest.mark.parametrize("purged", [True, False])
    @pytest.mark.parametrize(
        "provider", [PrinterProvider.DUET, PrinterProvider.MOONRAKER]
    )
    def test_keeps_unknown_results_out_of_totals_after_printer_changes(
        self,
        db_session,
        make_file,
        make_model,
        make_printer,
        make_print_job,
        purged,
        provider,
    ):
        printer = make_printer(provider=provider)
        job = make_print_job(
            make_file(make_model()),
            printer=printer,
            state=PrintJobState.FAILED,
            source="external",
            started_at=JANUARY,
            finished_at=FEBRUARY,
            error=PROVIDER_JOB_DISAPPEARED,
        )
        production_attempts.record(db_session, job, observed=True, end_observed=False)
        db_session.commit()
        expected = 0 if provider == PrinterProvider.DUET else 1
        assert sum(row.failed for row in monthly_printer_totals(db_session)) == expected

        if purged:
            job.printer_id = None
            db_session.flush()
            db_session.delete(printer)
        else:
            printer.provider = (
                PrinterProvider.MOONRAKER
                if provider == PrinterProvider.DUET
                else PrinterProvider.DUET
            )
        db_session.commit()
        assert sum(row.failed for row in monthly_printer_totals(db_session)) == expected

    @pytest.mark.parametrize(
        ("verdict", "totals"),
        [(None, (0, 0)), (PrintVerdict.GOOD, (1, 0)), (PrintVerdict.BAD, (0, 1))],
    )
    def test_counts_an_end_the_printer_did_not_explain_once_answered(
        self,
        db_session,
        make_file,
        make_model,
        make_printer,
        make_print_job,
        make_print_review,
        verdict,
        totals,
    ):
        job = make_print_job(
            make_file(make_model()),
            printer=make_printer(provider=PrinterProvider.BAMBU_LAN),
            state=PrintJobState.FAILED,
            source="vault",
            started_at=JANUARY,
            finished_at=FEBRUARY,
            error="print_end_unexplained",
        )
        if verdict is not None:
            make_print_review(job, verdict=verdict)

        rows = monthly_printer_totals(db_session)
        assert (
            sum(row.completed for row in rows),
            sum(row.failed for row in rows),
        ) == totals

    @pytest.mark.parametrize(
        ("verdict", "totals"),
        [(PrintVerdict.GOOD, (1, 0)), (PrintVerdict.BAD, (0, 1))],
    )
    def test_an_answer_settles_a_result_the_monitor_lost(
        self,
        db_session,
        make_file,
        make_model,
        make_printer,
        make_print_job,
        make_print_review,
        verdict,
        totals,
    ):
        job = make_print_job(
            make_file(make_model()),
            printer=make_printer(provider=PrinterProvider.DUET),
            state=PrintJobState.FAILED,
            source="external",
            started_at=JANUARY,
            finished_at=FEBRUARY,
            error=PROVIDER_JOB_DISAPPEARED,
        )
        production_attempts.record(db_session, job, observed=True, end_observed=False)
        db_session.commit()
        make_print_review(job, verdict=verdict)

        [month] = monthly_printer_totals(db_session)

        assert (month.completed, month.failed) == totals

    def test_reconciles_completed_counts_filament_cost(
        self, db_session, make_model, make_file, make_printer, make_print_job
    ):
        file = make_file(make_model())
        printer = make_printer(name="Bench")
        make_print_job(
            file,
            printer=printer,
            state=PrintJobState.COMPLETED,
            finished_at=JANUARY,
            filament_g_effective=10,
            cost=1.2,
        )
        external_id, _ = ensure_unattributed_artifact(db_session)
        make_print_job(
            db_session.get_one(File, external_id),
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="external",
            finished_at=JANUARY,
            filament_g_effective=20,
            cost=2.3,
        )
        make_print_job(
            file, printer=printer, state=PrintJobState.COMPLETED, created_at=JANUARY
        )

        totals = monthly_printer_totals(db_session)
        historic = print_statistics(db_session, stats_window("all"))

        assert totals == [
            MonthlyPrinterTotals(
                date(2026, 1, 1), printer.id, "Bench", 3, 0, 0, 30, 3.5, 2, 2
            )
        ]
        [month] = historic.cost_over_time
        assert (month.print_count, month.filament_g, month.cost) == (3, 30, 3.5)

    def test_groups_by_printer_in_utc_months(
        self, db_session, make_model, make_file, make_printer, make_print_job
    ):
        file = make_file(make_model())
        printer = make_printer()
        make_print_job(file, state=PrintJobState.FAILED, created_at=JANUARY)
        make_print_job(
            file,
            printer=printer,
            state=PrintJobState.CANCELLED,
            created_at=JANUARY,
            finished_at=FEBRUARY,
        )
        make_print_job(
            file, printer=printer, state=PrintJobState.FAILED, created_at=JANUARY
        )

        totals = monthly_printer_totals(db_session)

        assert [
            (row.month, row.printer_id, row.failed, row.cancelled) for row in totals
        ] == [
            (date(2026, 1, 1), printer.id, 1, 0),
            (date(2026, 1, 1), None, 1, 0),
            (date(2026, 2, 1), printer.id, 0, 1),
        ]

    def test_preserves_known_zero(
        self, db_session, make_model, make_file, make_print_job
    ):
        file = make_file(make_model())
        make_print_job(
            file,
            state=PrintJobState.COMPLETED,
            created_at=JANUARY,
            cost=0,
            filament_g_effective=0,
        )
        make_print_job(file, state=PrintJobState.COMPLETED, created_at=FEBRUARY)

        january, february = monthly_printer_totals(db_session)

        assert (
            january.filament_g,
            january.total_cost,
            january.known_filament,
            january.known_cost,
        ) == (0, 0, 1, 1)
        assert (
            february.filament_g,
            february.total_cost,
            february.known_filament,
            february.known_cost,
        ) == (None, None, 0, 0)

    def test_excludes_nonterminal_jobs(
        self, db_session, make_model, make_file, make_print_job
    ):
        make_print_job(
            make_file(make_model()), state=PrintJobState.PRINTING, created_at=JANUARY
        )

        assert monthly_printer_totals(db_session) == []

    def test_excludes_failed_costs(
        self, db_session, make_model, make_file, make_print_job
    ):
        make_print_job(
            make_file(make_model()),
            state=PrintJobState.FAILED,
            created_at=JANUARY,
            cost=4,
            filament_g_effective=30,
        )

        [row] = monthly_printer_totals(db_session)

        assert (row.filament_g, row.total_cost, row.known_filament, row.known_cost) == (
            None,
            None,
            0,
            0,
        )

    @pytest.mark.parametrize(
        "record", ["job", "printer", "file", "model", "collection"]
    )
    def test_reflects_trash_state(
        self,
        db_session,
        make_collection,
        make_model,
        make_file,
        make_printer,
        make_print_job,
        record,
    ):
        collection = make_collection()
        model = make_model(collection_id=collection.id)
        file = make_file(model)
        printer = make_printer()
        job = make_print_job(
            file, printer=printer, state=PrintJobState.COMPLETED, created_at=JANUARY
        )
        trashed = {
            "job": job,
            "printer": printer,
            "file": file,
            "model": model,
            "collection": collection,
        }[record]
        trashed.deleted_at = FEBRUARY
        db_session.commit()

        assert monthly_printer_totals(db_session) == []

        trashed.deleted_at = None
        db_session.commit()

        [restored] = monthly_printer_totals(db_session)
        assert restored.completed == 1
