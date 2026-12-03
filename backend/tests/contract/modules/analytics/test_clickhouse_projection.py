"""Replayed updates reconcile to the same facts on a real ClickHouse server."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.db.models import PrintJobState
from app.modules.analytics.clickhouse_projection import (
    connect,
    project_print_jobs,
    projected_monthly_totals,
    projection_matches,
    rebuild_print_projection,
)
from app.modules.analytics.configuration import ClickHouseConfig, configured_analytics
from app.modules.analytics.monthly_prints import monthly_printer_totals
from app.modules.analytics.telemetry import append_clickhouse, from_snapshot
from app.modules.analytics.telemetry_archive import export_ledger, restore_ledger
from tests.containers import clickhouse_connection
from tests.factories import build_file, build_model, build_print_job, build_printer

pytestmark = pytest.mark.clickhouse


@pytest.fixture
def clickhouse_client(monkeypatch):
    monkeypatch.setitem(_overlay, "analytics_url", SecretStr(clickhouse_connection()))
    config = configured_analytics()
    assert isinstance(config, ClickHouseConfig)
    with connect(config) as client:
        for table in (
            "analytics_print_job",
            "analytics_print_job_build",
            "printer_telemetry",
            "printer_telemetry_restore",
        ):
            client.command(f"DROP TABLE IF EXISTS {table} SYNC")
        yield client


class TestClickHouseProjection:
    def test_reconciles_job_corrections_with_the_source(
        self, db_session, clickhouse_client
    ):
        printer = build_printer(db_session)
        other = build_printer(db_session)
        job = build_print_job(
            db_session,
            build_file(db_session, build_model(db_session)),
            printer=printer,
            state=PrintJobState.COMPLETED,
            cost=2.5,
        )
        rebuild_print_projection(db_session, clickhouse_client)
        project_print_jobs(db_session, clickhouse_client)
        db_session.commit()
        job.printer_id = other.id
        job.cost = 7
        db_session.commit()
        project_print_jobs(db_session, clickhouse_client)
        db_session.rollback()
        project_print_jobs(db_session, clickhouse_client)
        db_session.commit()

        assert projection_matches(db_session, clickhouse_client)
        assert projected_monthly_totals(clickhouse_client) == monthly_printer_totals(
            db_session
        )

        db_session.delete(job)
        db_session.commit()
        project_print_jobs(db_session, clickhouse_client)
        db_session.commit()

        assert projection_matches(db_session, clickhouse_client)
        assert projected_monthly_totals(clickhouse_client) == []


class TestClickHouseTelemetry:
    def test_restores_only_the_archived_telemetry(self, clickhouse_client, tmp_path):
        at = datetime.now(UTC)
        sample = from_snapshot(1, at, None, None)
        append_clickhouse(clickhouse_client, [sample], 90)
        append_clickhouse(clickhouse_client, [sample], 90)
        archive = tmp_path / "ledger.jsonl"
        manifest = export_ledger(archive)
        assert manifest is not None
        assert manifest["rows"] == 1
        append_clickhouse(
            clickhouse_client,
            [from_snapshot(2, at + timedelta(seconds=5), None, None)],
            90,
        )

        restore_ledger(archive)

        rows = clickhouse_client.query(
            "SELECT printer_id, state FROM printer_telemetry"
        ).result_rows
        assert rows == [(1, "offline")]
