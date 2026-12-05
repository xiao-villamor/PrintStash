"""Measure production analytics readers at the supported load."""

import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from statistics import quantiles
from time import perf_counter

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.modules.analytics import duckdb_projection
from app.modules.analytics.drilldown import duck_printer_job_page
from app.modules.analytics.duckdb_telemetry import ensure_duckdb_ledger
from app.modules.analytics.layout import TELEMETRY_TARGET_COLUMNS
from app.modules.analytics.outcomes import (
    PrintCombination,
    duck_build_outcomes,
    duck_combination_outcomes,
)
from app.modules.analytics.rollups import rebuild_duck_rollups
from app.modules.analytics.series import (
    GaugeSeries,
    SeriesName,
    TelemetrySeries,
    read_series,
)
from app.modules.analytics.telemetry_series import (
    TemperatureSeries,
    read_temperature_series,
)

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


def _assert_columnar_series(timezone: str) -> None:
    end = _START + timedelta(days=_DAYS)
    result = read_series(
        1, (SeriesName.NOZZLE, SeriesName.FAN), _START, end, timezone, None
    )
    assert isinstance(result, TelemetrySeries)
    assert len(result.t) <= 720
    assert sum(point.received for point in result.coverage) == _SAMPLES_PER_PRINTER
    nozzle = result.series[SeriesName.NOZZLE]
    assert isinstance(nozzle, GaugeSeries)
    assert max(value for value in nozzle.max if value is not None) == 220
    assert len(result.state) == _DAYS * 24
    assert result.state[0].starts_at == _START
    assert result.state[-1].ends_at == end
    assert not result.gaps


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

    @pytest.fixture(scope="class")
    @classmethod
    def telemetry_at_scale(cls, tmp_path_factory):
        path = tmp_path_factory.mktemp("analytics-scale") / "analytics.duckdb"
        with duckdb_projection.connect(path) as engine:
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
            targets = ", ".join(
                f"NULL::DOUBLE AS {column}" for column in TELEMETRY_TARGET_COLUMNS
            )
            for start, end in months:
                table = f"printer_telemetry_{start.year:04d}{start.month:02d}"
                engine.execute(
                    f"""
                    CREATE TABLE {table} AS
                    SELECT p AS printer_id, sample AS sampled_at,
                           CASE WHEN date_part('hour', sample) % 2 = 0 THEN 'printing' ELSE 'idle' END AS state,
                           NULL::BIGINT AS print_job_id,
                           200.0 + 20 * (date_part('minute', sample) % 2) AS nozzle_c,
                           50.0 AS bed_c, NULL::DOUBLE AS chamber_c, NULL::DOUBLE AS progress,
                           0.0 AS fan, NULL::DOUBLE AS speed, {targets}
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
        return path

    @pytest.fixture
    def telemetry(self, telemetry_at_scale, monkeypatch):
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", telemetry_at_scale.parent)

    def test_reads_temperature_series_within_budget(self, telemetry):
        elapsed = _p95(_assert_series)
        print(
            f"DuckDB series p95 ({_SAMPLES_PER_PRINTER * _PRINTERS} readings): {elapsed:.3f}s"
        )
        assert elapsed < _BUDGET

    @pytest.mark.parametrize("timezone", ["UTC", "Asia/Kathmandu"])
    def test_reads_columnar_series_within_budget(self, telemetry, timezone):
        elapsed = _p95(lambda: _assert_columnar_series(timezone))
        print(
            f"DuckDB columnar series p95 ({_SAMPLES_PER_PRINTER * _PRINTERS} readings, {timezone}): {elapsed:.3f}s"
        )
        assert elapsed < _BUDGET
