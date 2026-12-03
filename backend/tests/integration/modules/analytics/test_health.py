"""Operators can see unprojected work without reading either metrics engine."""

from pydantic import SecretStr

from app.core.config import _overlay
from app.db.models import JobKind, PrintJobState
from app.modules.analytics.health import projection_health
from app.modules.work import nudge


class TestProjectionHealth:
    def test_reports_disabled_as_an_optional_capability(self, db_session):
        assert projection_health(db_session) == {
            "ok": True,
            "available": False,
            "reason": "disabled",
        }

    def test_reports_backlog_before_a_projection_exists(
        self, db_session, make_file, make_model, make_print_job, monkeypatch, tmp_path
    ):
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics/prints.duckdb")
        )
        make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED)

        assert projection_health(db_session) == {
            "ok": True,
            "available": False,
            "reason": "rebuilding",
            "pending_changes": 1,
        }

    def test_reports_progress_after_the_background_job(
        self,
        db_session,
        make_file,
        make_model,
        make_print_job,
        monkeypatch,
        tmp_path,
        work_engine,
    ):
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics/prints.duckdb")
        )
        make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED)
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        result = projection_health(db_session)

        assert result["available"]
        assert result["pending_changes"] == 0
        assert result["last_projection_at"] is not None
