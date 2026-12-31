"""A projected printer's keyset cursor crosses equal timestamps without overlap."""

from datetime import UTC, datetime

from app.db.models import PrintJobState
from app.modules.analytics.drilldown import duck_printer_job_page
from app.modules.analytics.duckdb_projection import connect, rebuild_print_projection


class TestDuckDBPrinterJobPage:
    def test_continues_through_matching_timestamps(
        self, db_session, make_file, make_model, make_printer, make_print_job, tmp_path
    ):
        file = make_file(make_model())
        printer = make_printer()
        other = make_printer()
        at = datetime(2026, 1, 1, tzinfo=UTC)
        first = make_print_job(
            file, printer=printer, state=PrintJobState.FAILED, finished_at=at
        )
        second = make_print_job(
            file, printer=printer, state=PrintJobState.COMPLETED, finished_at=at
        )
        make_print_job(
            file, printer=other, state=PrintJobState.COMPLETED, finished_at=at
        )
        path = tmp_path / "analytics.duckdb"
        rebuild_print_projection(db_session, path)

        with connect(path) as stored:
            [latest] = duck_printer_job_page(stored, printer.id, 1)
            remainder = duck_printer_job_page(stored, printer.id, 2, latest.cursor)

        assert [row.id for row in [latest, *remainder]] == [second.id, first.id]
