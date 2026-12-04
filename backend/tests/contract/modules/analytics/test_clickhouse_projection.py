"""Replayed updates reconcile to the same facts on a real ClickHouse server."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.db.models import JobKind, PrintJobState, PrintTelemetrySummary
from app.modules.analytics.clickhouse_projection import (
    QueryClass,
    connect,
    project_print_jobs,
    projected_monthly_totals,
    projection_matches,
    rebuild_print_projection,
    signed_monthly_query,
)
from app.modules.analytics.configuration import ClickHouseConfig, configured_analytics
from app.modules.analytics.drilldown import clickhouse_printer_job_page
from app.modules.analytics.monthly_prints import monthly_printer_totals
from app.modules.analytics.reads import MonthlyAnalyticsReport, monthly_report
from app.modules.analytics.telemetry import append_clickhouse, from_snapshot
from app.modules.analytics.telemetry_archive import export_ledger, restore_ledger
from app.modules.work import nudge
from tests.containers import clickhouse_connection
from tests.factories import build_file, build_model, build_print_job, build_printer

pytestmark = pytest.mark.clickhouse


@pytest.fixture
def clickhouse_client(monkeypatch):
    write_url = clickhouse_connection()
    monkeypatch.setitem(_overlay, "analytics_url", SecretStr(write_url))
    read_url = write_url.replace(
        "printstash_writer:clickhouse-test-writer",
        "printstash_reader:clickhouse-test-reader",
    )
    monkeypatch.setitem(_overlay, "analytics_read_url", SecretStr(read_url))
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

    def test_reads_the_signed_monthly_projection(self, db_session, clickhouse_client):
        job = build_print_job(
            db_session,
            build_file(db_session, build_model(db_session)),
            printer=build_printer(db_session),
            state=PrintJobState.COMPLETED,
            cost=2.5,
        )
        rebuild_print_projection(db_session, clickhouse_client)

        report = clickhouse_client.query(
            signed_monthly_query(), settings={"force_optimize_projection": 1}
        ).result_rows

        assert report[0][1] == job.printer_id
        assert report[0][7] == 2.5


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

    def test_reads_temperature_rollups_without_counting_offline_samples(
        self, clickhouse_client
    ):
        from dataclasses import replace

        from app.modules.analytics.telemetry import TelemetryPrinterState
        from app.modules.analytics.telemetry_series import (
            TemperatureSeries,
            read_temperature_series,
        )

        start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        sample = from_snapshot(1, start, None, None)
        append_clickhouse(
            clickhouse_client,
            [replace(sample, state=TelemetryPrinterState.IDLE, nozzle_c=199)],
            90,
        )
        append_clickhouse(
            clickhouse_client,
            [replace(sample, sampled_at=start + timedelta(seconds=5))],
            90,
        )

        series = read_temperature_series(1, start, start + timedelta(days=1))

        assert isinstance(series, TemperatureSeries)
        assert (series.points[0].samples, series.points[0].nozzle_max_c) == (1, 199)
        assert series.points[1].samples == 0


class TestClickHouseReadAccount:
    def test_denies_ddl_on_the_analytics_database(self, clickhouse_client):
        from clickhouse_connect.driver.exceptions import DatabaseError

        config = configured_analytics()
        assert isinstance(config, ClickHouseConfig)
        with connect(config, read=QueryClass.INTERACTIVE) as reader:
            assert reader.command("SELECT currentUser()") == "printstash_reader"
            with pytest.raises(DatabaseError, match="READONLY|ACCESS_DENIED"):
                reader.command(
                    "CREATE TABLE should_not_exist (id UInt64) ENGINE = Memory"
                )

    def test_reconciles_a_retention_change_without_replacing_the_ledger(
        self, clickhouse_client
    ):
        append_clickhouse(
            clickhouse_client, [from_snapshot(1, datetime.now(UTC), None, None)], 90
        )
        append_clickhouse(clickhouse_client, [], 30)
        shortened = str(
            clickhouse_client.command("SHOW CREATE TABLE printer_telemetry")
        )
        assert "toIntervalDay(30)" in shortened

        append_clickhouse(clickhouse_client, [], None)
        assert "TTL " not in str(
            clickhouse_client.command("SHOW CREATE TABLE printer_telemetry")
        )
        assert clickhouse_client.query(
            "SELECT count() FROM printer_telemetry"
        ).result_rows == [(1,)]


class TestClickHouseAnalyticsJobs:
    def test_recovers_a_missing_native_projection(
        self, db_session, clickhouse_client, work_engine
    ):
        job = build_print_job(
            db_session,
            build_file(db_session, build_model(db_session)),
            printer=build_printer(db_session),
            state=PrintJobState.COMPLETED,
            cost=2.5,
        )
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        clickhouse_client.command("DROP TABLE analytics_print_job SYNC")
        job.cost = 7
        db_session.commit()

        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        report = monthly_report(20, 0, None)
        assert isinstance(report, MonthlyAnalyticsReport)
        assert report.stale is False
        [row] = report.rows
        assert row.total_cost == 7

    def test_freezes_the_summary_from_native_samples(
        self, db_session, clickhouse_client, monkeypatch
    ):
        from unittest.mock import Mock

        from printstash_core.printers.models import (
            PrinterSnapshot,
            PrintSnapshot,
            TemperatureSnapshot,
        )

        from app.modules.analytics.thermal_jobs import definition

        monkeypatch.setitem(_overlay, "analytics_telemetry_enabled", True)
        start = datetime.now(UTC).replace(second=0, microsecond=0)
        printer = build_printer(db_session)
        job = build_print_job(
            db_session,
            build_file(db_session, build_model(db_session)),
            printer=printer,
            state=PrintJobState.COMPLETED,
            started_at=start,
            finished_at=start + timedelta(seconds=5),
        )
        snapshot = PrinterSnapshot(
            print=PrintSnapshot(state="printing"),
            temperatures={"extruder": TemperatureSnapshot(215)},
        )
        append_clickhouse(
            clickhouse_client, [from_snapshot(printer.id, start, snapshot, job.id)], 90
        )

        definition().steps[0].fn(Mock(subject_key=str(job.id)))

        result = db_session.get_one(PrintTelemetrySummary, job.id)
        assert (result.samples, result.missed_samples, result.nozzle_peak_c) == (
            1,
            1,
            215,
        )

    def test_records_a_native_telemetry_occurrence(
        self, db_session, clickhouse_client, monkeypatch, work_engine
    ):
        from unittest.mock import AsyncMock, Mock

        from printstash_core.printers import Capability
        from printstash_core.printers.models import ProviderCapabilities

        from app.modules.analytics import telemetry_jobs

        monkeypatch.setitem(_overlay, "analytics_telemetry_enabled", True)
        printer = build_printer(db_session)
        provider = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={"extruder": {"temperature": 208}}),
        )
        monkeypatch.setattr(
            telemetry_jobs, "provider_builder", lambda: lambda _: provider
        )

        nudge(JobKind.ANALYTICS_TELEMETRY)
        work_engine.drain()

        assert clickhouse_client.query(
            "SELECT DISTINCT printer_id, nozzle_c FROM printer_telemetry"
        ).result_rows == [(printer.id, 208)]


class TestClickHousePrinterJobPage:
    def test_continues_through_matching_timestamps(self, db_session, clickhouse_client):
        file = build_file(db_session, build_model(db_session))
        printer = build_printer(db_session)
        other = build_printer(db_session)
        at = datetime(2026, 1, 1, tzinfo=UTC)
        first = build_print_job(
            db_session,
            file,
            printer=printer,
            state=PrintJobState.FAILED,
            finished_at=at,
        )
        second = build_print_job(
            db_session,
            file,
            printer=printer,
            state=PrintJobState.COMPLETED,
            finished_at=at,
        )
        build_print_job(
            db_session, file, printer=other, state=PrintJobState.FAILED, finished_at=at
        )
        rebuild_print_projection(db_session, clickhouse_client)

        [latest] = clickhouse_printer_job_page(clickhouse_client, printer.id, 1)
        remainder = clickhouse_printer_job_page(
            clickhouse_client, printer.id, 2, latest.cursor
        )

        assert [row.id for row in [latest, *remainder]] == [second.id, first.id]
