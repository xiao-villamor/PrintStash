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

    def test_keeps_the_older_generation_readable_when_disk_space_is_low(
        self,
        db_session,
        make_file,
        make_model,
        make_print_job,
        monkeypatch,
        tmp_path,
        work_engine,
    ):
        from types import SimpleNamespace

        from app.db.models import AnalyticsProjectionState
        from app.modules.analytics.duckdb_projection import projected_monthly_totals

        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED)
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        state = db_session.get_one(AnalyticsProjectionState, 1)
        state.layout = 1
        db_session.commit()
        monkeypatch.setattr(
            "app.modules.analytics.duckdb_projection.shutil.disk_usage",
            lambda _: SimpleNamespace(free=0),
        )

        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        assert projection_health(db_session)["reason"] == "insufficient_disk_space"
        assert projection_health(db_session)["available"] is True
        assert projected_monthly_totals(tmp_path / "analytics.duckdb")[0].completed == 1
