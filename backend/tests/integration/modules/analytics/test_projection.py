"""Late thermal results stay attached to their projected print."""

from app.db.models import PrintJobState, PrintTelemetrySummary
from app.modules.analytics.duckdb_projection import connect, project_print_jobs
from app.modules.analytics.outbox import record_print_change


class TestThermalProjection:
    def test_projects_a_summary_after_the_print_was_already_materialized(
        self, db_session, make_model, make_file, make_print_job, tmp_path
    ):
        job = make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED)
        path = tmp_path / "analytics.duckdb"
        project_print_jobs(db_session, path)
        db_session.commit()
        db_session.add(
            PrintTelemetrySummary(
                print_job_id=job.id, samples=4, missed_samples=1, nozzle_peak_c=220
            )
        )
        record_print_change(db_session, job.id)
        db_session.commit()

        project_print_jobs(db_session, path)
        db_session.commit()

        with connect(path) as analytics:
            assert analytics.execute(
                "SELECT samples, missed_samples, nozzle_peak_c FROM print_job"
            ).fetchone() == (4, 1, 220)
