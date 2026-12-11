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
    def test_locks_external_access_configuration(self, tmp_path):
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

    def test_rolls_back_fact_updates_if_the_monthly_summary_write_fails(
        self, db_session, make_model, make_file, make_print_job, tmp_path
    ):
        job = make_print_job(
            make_file(make_model()), state=PrintJobState.COMPLETED, cost=2.5
        )
        path = tmp_path / "analytics.duckdb"
        project_print_jobs(db_session, path)
        db_session.commit()
        job.cost = 7
        db_session.commit()
        with connect(path) as stored:
            stored.execute("ALTER TABLE print_job_monthly ADD COLUMN extra VARCHAR")

        with pytest.raises(duckdb.BinderException):
            project_print_jobs(db_session, path)

        with connect(path) as stored:
            assert stored.execute("SELECT cost FROM print_job").fetchone() == (2.5,)
            assert stored.execute(
                "SELECT total_cost FROM print_job_monthly"
            ).fetchone() == (2.5,)

    def test_a_parallel_cursor_sees_only_committed_rows(self, tmp_path):
        path = tmp_path / "analytics.duckdb"
        with connect(path) as writer:
            writer.execute("CREATE TABLE example (value INT)")
            writer.begin()
            writer.execute("INSERT INTO example VALUES (7)")
            with connect(path) as reader:
                assert reader.execute("SELECT value FROM example").fetchone() is None
                writer.commit()
                assert reader.execute("SELECT value FROM example").fetchone() == (7,)

    def test_reads_older_projections_without_a_monthly_table(
        self, db_session, make_model, make_file, make_print_job, tmp_path
    ):
        make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED, cost=2.5)
        path = tmp_path / "analytics.duckdb"
        project_print_jobs(db_session, path)
        with connect(path) as stored:
            stored.execute("DROP TABLE print_job_monthly")

        [row] = projected_monthly_totals(path)

        assert row.total_cost == 2.5

    def test_rejects_a_database_without_a_fact_table(self, db_session, tmp_path):
        from app.modules.analytics.duckdb_projection import projection_matches

        path = tmp_path / "analytics.duckdb"
        with connect(path):
            pass

        assert projection_matches(db_session, path) is False

    def test_moves_a_print_out_of_its_previous_month(
        self, db_session, make_model, make_file, make_printer, make_print_job, tmp_path
    ):
        job = make_print_job(
            make_file(make_model()),
            printer=make_printer(),
            state=PrintJobState.COMPLETED,
            finished_at=datetime(2026, 1, 15),
        )
        path = tmp_path / "analytics.duckdb"
        project_print_jobs(db_session, path)
        db_session.commit()
        job.finished_at = datetime(2026, 3, 15)
        db_session.add(job)
        db_session.commit()

        project_print_jobs(db_session, path)
        db_session.commit()

        assert projected_monthly_totals(path) == monthly_printer_totals(db_session)
        assert [month.month.month for month in projected_monthly_totals(path)] == [3]
