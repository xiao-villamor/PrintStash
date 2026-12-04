"""Late thermal results stay attached to their projected print."""

from app.db.models import PrintJobState
from app.modules.analytics.duckdb_projection import connect, project_print_jobs
from tests.factories.analytics import build_print_telemetry_summary


class TestThermalProjection:
    def test_projects_a_summary_after_the_print_was_already_materialized(
        self, db_session, make_model, make_file, make_print_job, tmp_path
    ):
        job = make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED)
        path = tmp_path / "analytics.duckdb"
        project_print_jobs(db_session, path)
        db_session.commit()
        build_print_telemetry_summary(db_session, job)

        project_print_jobs(db_session, path)
        db_session.commit()

        with connect(path) as analytics:
            assert analytics.execute(
                "SELECT samples, missed_samples, nozzle_peak_c FROM print_job"
            ).fetchone() == (4, 1, 220)
