"""DuckDB projection preserves committed facts across replay and deletion."""

from datetime import datetime

import duckdb
import pytest
from sqlalchemy import delete

from app.db.models import PrintJob, PrintJobState
from app.modules.analytics.duckdb_projection import (
    connect,
    project_print_jobs,
    projected_monthly_totals,
)
from app.modules.analytics.monthly_prints import monthly_printer_totals
from app.modules.analytics.outbox import pending_print_jobs


class TestProjectPrintJobs:
    def test_locks_external_access_and_extension_settings(self, tmp_path):
        with connect(tmp_path / "analytics.duckdb") as stored:
            assert stored.execute(
                "SELECT current_setting('enable_external_access'), "
                "current_setting('autoinstall_known_extensions'), "
                "current_setting('autoload_known_extensions')"
            ).fetchone() == (False, False, False)
            with pytest.raises(duckdb.InvalidInputException, match="configuration"):
                stored.execute("SET TimeZone = 'UTC'")

    def test_projects_the_same_monthly_totals(
        self, db_session, make_model, make_file, make_printer, make_print_job, tmp_path
    ):
        make_print_job(
            make_file(make_model()),
            printer=make_printer(),
            state=PrintJobState.COMPLETED,
            finished_at=datetime(2026, 1, 15),
            cost=2.5,
            filament_g_effective=25,
        )
        path = tmp_path / "analytics.duckdb"

        assert project_print_jobs(db_session, path) == 1
        db_session.commit()

        assert projected_monthly_totals(path) == monthly_printer_totals(db_session)
        assert pending_print_jobs(db_session) == []

    def test_replays_without_double_counting(
        self, db_session, make_model, make_file, make_print_job, tmp_path
    ):
        make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED, cost=2.5)
        path = tmp_path / "analytics.duckdb"

        project_print_jobs(db_session, path)
        db_session.rollback()
        project_print_jobs(db_session, path)
        db_session.commit()

        [month] = projected_monthly_totals(path)
        assert month.completed == 1
        assert month.total_cost == 2.5

    def test_removes_a_deleted_job_from_the_report(
        self, db_session, make_model, make_file, make_print_job, tmp_path
    ):
        job = make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED)
        path = tmp_path / "analytics.duckdb"
        project_print_jobs(db_session, path)
        db_session.commit()
        db_session.execute(delete(PrintJob).where(PrintJob.id == job.id))
        db_session.commit()

        project_print_jobs(db_session, path)
        db_session.commit()

        assert projected_monthly_totals(path) == []

    def test_reflects_a_trashed_parent(
        self,
        db_session,
        make_collection,
        make_model,
        make_file,
        make_print_job,
        tmp_path,
    ):
        collection = make_collection()
        file = make_file(make_model(collection_id=collection.id))
        make_print_job(file, state=PrintJobState.COMPLETED)
        path = tmp_path / "analytics.duckdb"
        project_print_jobs(db_session, path)
        db_session.commit()
        collection.deleted_at = datetime(2026, 1, 15)
        db_session.commit()

        project_print_jobs(db_session, path)
        db_session.commit()

        assert projected_monthly_totals(path) == []
