"""The reconciler discovers and drains committed analytics work."""

from datetime import timedelta

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import (
    AnalyticsProjectionState,
    JobKind,
    LibraryRevision,
    PrintJobState,
)
from app.modules.analytics.duckdb_projection import connect, projected_monthly_totals
from app.modules.analytics.outbox import pending_print_jobs
from app.modules.work import events, nudge


@pytest.fixture
def analytics_path(monkeypatch, tmp_path):
    monkeypatch.setitem(_overlay, "data_root", tmp_path)
    monkeypatch.setitem(
        _overlay, "analytics_url", SecretStr("duckdb:///analytics/prints.duckdb")
    )
    return tmp_path / "analytics" / "prints.duckdb"


class TestAnalyticsProjectJob:
    def test_projects_a_committed_print_job(
        self,
        db_session,
        make_file,
        make_model,
        make_print_job,
        analytics_path,
        work_engine,
        monkeypatch,
    ):
        notices: list[str] = []
        monkeypatch.setattr(
            events, "analytics_changed", lambda: notices.append("ready")
        )
        make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED, cost=2.5)

        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        assert pending_print_jobs(db_session) == []
        [row] = projected_monthly_totals(analytics_path)
        assert row.completed == 1
        assert notices == ["ready"]
        assert row.total_cost == 2.5

    def test_recovers_a_missing_materialization(
        self,
        db_session,
        make_file,
        make_model,
        make_print_job,
        analytics_path,
        work_engine,
    ):
        make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED, cost=2.5)
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        assert pending_print_jobs(db_session) == []
        analytics_path.unlink()

        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        [row] = projected_monthly_totals(analytics_path)
        assert row.total_cost == 2.5

    def test_rebuilds_after_source_epoch_changes(
        self,
        db_session,
        make_file,
        make_model,
        make_print_job,
        analytics_path,
        work_engine,
    ):
        make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED, cost=2.5)
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        with connect(analytics_path) as stored:
            stored.execute("UPDATE print_job SET cost = 9")
        source = db_session.get_one(LibraryRevision, 1)
        source.epoch = "a" * 32
        db_session.commit()

        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        [row] = projected_monthly_totals(analytics_path)
        assert row.total_cost == 2.5

    def test_scheduled_verification_repairs_a_projection_with_no_pending_jobs(
        self,
        db_session,
        make_file,
        make_model,
        make_print_job,
        analytics_path,
        work_engine,
    ):
        make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED, cost=2.5)
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        assert pending_print_jobs(db_session) == []
        with connect(analytics_path) as stored:
            stored.execute("UPDATE print_job SET cost = 9")
        generation = db_session.get_one(AnalyticsProjectionState, 1)
        generation.verified_at = utcnow() - timedelta(days=2)
        db_session.commit()

        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        [row] = projected_monthly_totals(analytics_path)
        assert row.total_cost == 2.5
