"""The reconciler discovers and drains committed analytics work."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.core.telemetry_sampling import TelemetryInterval
from app.core.time import utcnow
from app.db.models import (
    AnalyticsProjectionState,
    JobKind,
    LibraryRevision,
    PrintJobState,
)
from app.modules.analytics.duckdb_projection import connect, projected_monthly_totals
from app.modules.analytics.outbox import pending_print_jobs
from app.modules.analytics.telemetry import append_duckdb, from_snapshot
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
        notices: list[tuple[str, dict[str, object]]] = []
        monkeypatch.setattr(
            events,
            "_publish",
            lambda channel, payload: notices.append((channel, payload)),
        )
        make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED, cost=2.5)

        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        assert pending_print_jobs(db_session) == []
        [row] = projected_monthly_totals(analytics_path)
        assert row.completed == 1
        assert [
            (channel, payload)
            for channel, payload in notices
            if channel.startswith("analytics:")
        ] == [
            ("analytics:changed", {"type": "analytics_changed"}),
            ("analytics:insights", {"type": "analytics_insights_changed"}),
        ]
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

    def test_an_update_takes_sent_files_out_of_an_old_report(
        self,
        db_session,
        make_file,
        make_model,
        make_print_job,
        analytics_path,
        work_engine,
    ):
        """Layout 6 counted a file that was only sent as a completed print."""
        file = make_file(make_model())
        make_print_job(file, state=PrintJobState.COMPLETED, cost=2.5)
        sent = make_print_job(file, state=PrintJobState.COMPLETED, cost=4)
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        sent.start_requested_at = None
        db_session.get_one(AnalyticsProjectionState, 1).layout = 6
        db_session.commit()
        assert pending_print_jobs(db_session) == []
        [stale] = projected_monthly_totals(analytics_path)
        assert stale.completed == 2

        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        [row] = projected_monthly_totals(analytics_path)
        assert (row.completed, row.total_cost) == (1, 2.5)

    def test_keeps_the_telemetry_ledger_through_a_generation_rebuild(
        self, db_session, analytics_path, work_engine
    ):
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        state = db_session.get_one(AnalyticsProjectionState, 1)
        state.layout_fingerprint = "0" * 64
        db_session.commit()
        sampled = datetime(2026, 1, 1, tzinfo=UTC)
        append_duckdb(
            analytics_path,
            [from_snapshot(1, sampled, None, None)],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )

        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        db_session.refresh(state)
        assert state.layout_fingerprint != "0" * 64
        with connect(analytics_path) as analytics:
            assert analytics.sql(
                "SELECT sampled_at, state FROM printer_telemetry"
            ).fetchall() == [(sampled.replace(tzinfo=None), "offline")]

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
