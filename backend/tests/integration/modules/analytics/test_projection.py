"""Late thermal results stay attached to their projected print."""

import pytest

from app.db.models import FailureCategory, PrintJobState, PrintVerdict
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


class TestVerdictProjection:
    @pytest.fixture
    def projected(
        self,
        db_session,
        make_model,
        make_file,
        make_print_job,
        make_print_review,
        tmp_path,
    ):
        """What the analytics file says of one print, after a verdict on it."""
        job = make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED)
        path = tmp_path / "analytics.duckdb"
        project_print_jobs(db_session, path)
        db_session.commit()

        def _projected(**review):
            make_print_review(job, **review)
            project_print_jobs(db_session, path)
            db_session.commit()
            with connect(path) as analytics:
                return analytics.execute(
                    "SELECT state, failure_category FROM print_job"
                ).fetchone()

        return _projected

    @pytest.mark.parametrize(
        ("review", "facts"),
        [
            ({"failure_category": FailureCategory.CLOG}, ("failed", "clog")),
            ({}, ("failed", "unknown")),
            ({"verdict": PrintVerdict.GOOD}, ("completed", None)),
        ],
        ids=["reason", "no-reason", "good"],
    )
    def test_a_verdict_reaches_a_print_already_projected(
        self, projected, review, facts
    ):
        assert projected(**review) == facts
