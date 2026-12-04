"""Measure the production monthly and temperature readers at the analytics scale."""

import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from statistics import quantiles
from time import perf_counter

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.modules.analytics import clickhouse_projection, duckdb_projection
from app.modules.analytics.configuration import ClickHouseConfig, configured_analytics
from app.modules.analytics.drilldown import (
    clickhouse_printer_job_page,
    duck_printer_job_page,
)
from app.modules.analytics.duckdb_telemetry import ensure_duckdb_ledger
from app.modules.analytics.outcomes import (
    PrintCombination,
    clickhouse_combination_outcomes,
    duck_build_outcomes,
    duck_combination_outcomes,
)
from app.modules.analytics.rollups import rebuild_duck_rollups
from app.modules.analytics.telemetry import ensure_clickhouse_ledger
from app.modules.analytics.telemetry_series import (
    TemperatureSeries,
    read_temperature_series,
)
from tests.containers import clickhouse_connection

pytestmark = pytest.mark.scale

_PRINTERS = 10
_PRINTS = 100_000
_START = datetime(2026, 1, 1, tzinfo=UTC)
_DAYS = int(os.environ.get("PRINTSTASH_ANALYTICS_SCALE_DAYS", "365"))
_SAMPLES_PER_PRINTER = _DAYS * 86400 // 5
_BUDGET = 0.3


def _p95(read: Callable[[], object]) -> float:
    read()
    samples = []
    for _ in range(20):
        before = perf_counter()
        read()
        samples.append(perf_counter() - before)
    return quantiles(samples, n=20, method="inclusive")[-1]


def _assert_series() -> TemperatureSeries:
    result = read_temperature_series(1, _START, _START + timedelta(days=_DAYS))
    assert isinstance(result, TemperatureSeries)
    assert len(result.points) <= 720
    assert sum(point.samples for point in result.points) == _SAMPLES_PER_PRINTER
    assert (
        max(
            point.nozzle_max_c
            for point in result.points
            if point.nozzle_max_c is not None
        )
        == 220
    )
    return result


class TestDuckDBAnalyticsAtScale:
    @pytest.fixture
    def analytics(self, monkeypatch, tmp_path):
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        path = tmp_path / "analytics.duckdb"
        with duckdb_projection.connect(path) as engine:
            duckdb_projection._ensure_table(engine, "print_job")
            engine.execute(
                """
                INSERT INTO print_job (id, revision, printer_id, printer_name, occurred_at, state, filament_g, cost, model_id, material_type)
                SELECT i + 1, 1, i % 10 + 1, 'printer', TIMESTAMP '2026-01-01' + (i % 365) * INTERVAL 1 DAY,
                       'completed', 25, 2.5, i % 997 + 1, 'PLA'
                FROM range(?) AS r(i)
                """,
                [_PRINTS],
            )
            duckdb_projection._build_monthly(engine)
            duck_build_outcomes(engine)
            engine.execute(
                "CREATE INDEX analytics_by_printer ON print_job (printer_id)"
            )
            engine.execute("CREATE INDEX analytics_by_model ON print_job (model_id)")
        return path

    def test_reads_monthly_totals_within_budget(self, analytics):
        def read():
            groups = duckdb_projection.projected_monthly_totals(analytics)
            assert sum(item.completed for item in groups) == _PRINTS

        elapsed = _p95(read)
        print(f"DuckDB monthly p95 ({_PRINTS} jobs): {elapsed:.3f}s")
        assert elapsed < _BUDGET

    def test_reads_compound_outcomes_within_budget(self, analytics):
        combo = PrintCombination(1, 1, "PLA")

        def read():
            with duckdb_projection.connect(analytics) as engine:
                assert duck_combination_outcomes(engine, combo).completed == 11

        elapsed = _p95(read)
        print(f"DuckDB lookup p95 ({_PRINTS} jobs): {elapsed:.3f}s")
        assert elapsed < 0.05

    def test_reads_printer_drilldown_within_budget(self, analytics):
        def read():
            with duckdb_projection.connect(analytics) as engine:
                page = duck_printer_job_page(engine, 1, 30)
                assert len(page) == 30
                next_page = duck_printer_job_page(engine, 1, 30, page[-1].cursor)
                assert not {item.id for item in page} & {item.id for item in next_page}

        elapsed = _p95(read)
        print(f"DuckDB drilldown p95 ({_PRINTS} jobs): {elapsed:.3f}s")
        assert elapsed < 0.2

    def test_reads_temperature_series_within_budget(self, analytics):
        with duckdb_projection.connect(analytics) as engine:
            ensure_duckdb_ledger(engine)
            # Seed by month in the production sort order. The generator bypasses
            # dedupe bookkeeping to measure the reader independently of ingestion.
            months = engine.execute(
                """
                SELECT start_at, least(start_at + INTERVAL 1 MONTH, TIMESTAMP '2026-01-01' + ? * INTERVAL 1 DAY)
                FROM generate_series(TIMESTAMP '2026-01-01', TIMESTAMP '2026-01-01' + (? - 1) * INTERVAL 1 DAY,
                                     INTERVAL 1 MONTH) AS dates(start_at)
                """,
                [_DAYS, _DAYS],
            ).fetchall()
            clauses = []
            for start, end in months:
                table = f"printer_telemetry_{start.year:04d}{start.month:02d}"
                engine.execute(
                    f"""
                    CREATE TABLE {table} AS
                    SELECT p AS printer_id, sample AS sampled_at, 'idle' AS state, NULL::BIGINT AS print_job_id,
                           200.0 + 20 * (date_part('minute', sample) % 2) AS nozzle_c,
                           50.0 AS bed_c, NULL::DOUBLE AS chamber_c, NULL::DOUBLE AS progress,
                           0.0 AS fan, NULL::DOUBLE AS speed
                    FROM range(1, ?) AS printers(p)
                    CROSS JOIN range(?::TIMESTAMP, ?::TIMESTAMP, INTERVAL 5 SECOND) AS samples(sample)
                    ORDER BY printer_id, sampled_at
                    """,
                    [_PRINTERS + 1, start, end],
                )
                clauses.append(f"SELECT * FROM {table}")
            engine.execute(
                "CREATE OR REPLACE VIEW printer_telemetry AS "
                + " UNION ALL ".join(clauses)
            )
            rebuild_duck_rollups(engine)

        elapsed = _p95(_assert_series)
        print(
            f"DuckDB series p95 ({_SAMPLES_PER_PRINTER * _PRINTERS} readings): {elapsed:.3f}s"
        )
        assert elapsed < _BUDGET


@pytest.mark.clickhouse
class TestClickHouseAnalyticsAtScale:
    @pytest.fixture
    def analytics(self, monkeypatch):
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr(clickhouse_connection())
        )
        config = configured_analytics()
        assert isinstance(config, ClickHouseConfig)
        with clickhouse_projection.connect(config) as client:
            for table in ("analytics_print_job", "printer_telemetry"):
                client.command(f"DROP TABLE IF EXISTS {table} SYNC")
            yield client

    @pytest.fixture
    def prints(self, analytics):
        analytics.command(clickhouse_projection.print_table_ddl("analytics_print_job"))
        analytics.command(
            """
            INSERT INTO analytics_print_job (id, revision, printer_id, printer_name, occurred_at, state, filament_g, cost, sign, model_id, material_type)
            SELECT number + 1, 1, modulo(number, 10) + 1, 'printer', toDateTime64('2026-01-01', 6, 'UTC') + toIntervalDay(modulo(number, 365)),
                   'completed', 25, 2.5, 1, modulo(number, 997) + 1, 'PLA'
            FROM numbers(%(prints)s)
            """,
            parameters={"prints": _PRINTS},
        )

        return analytics

    def test_reads_monthly_totals_within_budget(self, prints):
        def read():
            groups = clickhouse_projection.projected_monthly_totals(prints)
            assert sum(item.completed for item in groups) == _PRINTS

        elapsed = _p95(read)
        print(f"ClickHouse monthly p95 ({_PRINTS} jobs): {elapsed:.3f}s")
        assert elapsed < _BUDGET

    def test_reads_compound_outcomes_within_budget(self, prints):
        combo = PrintCombination(1, 1, "PLA")

        def read():
            assert clickhouse_combination_outcomes(prints, combo).completed == 11

        elapsed = _p95(read)
        print(f"ClickHouse lookup p95 ({_PRINTS} jobs): {elapsed:.3f}s")
        assert elapsed < 0.05

    def test_reads_printer_drilldown_within_budget(self, prints):
        def read():
            page = clickhouse_printer_job_page(prints, 1, 30)
            assert len(page) == 30
            next_page = clickhouse_printer_job_page(prints, 1, 30, page[-1].cursor)
            assert not {item.id for item in page} & {item.id for item in next_page}

        elapsed = _p95(read)
        print(f"ClickHouse drilldown p95 ({_PRINTS} jobs): {elapsed:.3f}s")
        assert elapsed < 0.2

    def test_reads_temperature_series_within_budget(self, analytics):
        ensure_clickhouse_ledger(analytics, None)
        for printer in range(1, _PRINTERS + 1):
            analytics.command(
                """
                INSERT INTO printer_telemetry (printer_id, sampled_at, state, nozzle_c, bed_c, fan)
                SELECT %(printer)s, toDateTime64('2026-01-01', 6, 'UTC') + toIntervalSecond(number * 5),
                       'idle', 200.0 + 20 * (modulo(intDiv(number, 12), 2)), 50.0, 0.0
                FROM numbers(%(samples)s)
                SETTINGS max_partitions_per_insert_block = 400, max_threads = 2
                """,
                parameters={"printer": printer, "samples": _SAMPLES_PER_PRINTER},
            )

        elapsed = _p95(_assert_series)
        print(
            f"ClickHouse series p95 ({_SAMPLES_PER_PRINTER * _PRINTERS} readings): {elapsed:.3f}s"
        )
        assert elapsed < _BUDGET
