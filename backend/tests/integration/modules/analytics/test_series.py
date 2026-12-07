"""DuckDB rollups and raw samples produce the same public series."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.modules.analytics.duckdb_projection import connect
from app.modules.analytics.rollups import Resolution
from app.modules.analytics.series import (
    GaugeSeries,
    LastSeries,
    SeriesName,
    SeriesTier,
    TelemetrySeries,
    read_series,
)
from app.modules.analytics.series_window import SeriesStep
from app.modules.analytics.telemetry import TelemetryPrinterState as State
from app.modules.analytics.telemetry import TelemetrySample, append_duckdb

_START = datetime(2026, 3, 29, tzinfo=UTC)


@pytest.fixture
def ledger(monkeypatch, tmp_path):
    monkeypatch.setitem(_overlay, "data_root", tmp_path)
    monkeypatch.setitem(
        _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
    )
    return tmp_path / "analytics.duckdb"


class TestReadSeries:
    @pytest.mark.parametrize(
        ("timezone", "step", "tier"),
        [
            pytest.param(
                "UTC",
                SeriesStep.FIVE_MINUTES,
                SeriesTier.MINUTE,
                id="utc-minute-source",
            ),
            pytest.param("UTC", SeriesStep.HOUR, SeriesTier.HOUR, id="utc-hour-source"),
            pytest.param(
                "Europe/Madrid",
                SeriesStep.SIX_HOURS,
                SeriesTier.HOUR,
                id="madrid-six-hour",
            ),
            pytest.param(
                "Europe/Madrid", SeriesStep.DAY, SeriesTier.HOUR, id="madrid-day"
            ),
            pytest.param(
                "Asia/Kolkata", SeriesStep.DAY, SeriesTier.MINUTE, id="kolkata-day"
            ),
            pytest.param(
                "Asia/Kathmandu", SeriesStep.DAY, SeriesTier.MINUTE, id="kathmandu-day"
            ),
        ],
    )
    def test_rollup_matches_raw_samples(self, ledger, timezone, step, tier):
        boundary = _START.astimezone(ZoneInfo(timezone)).replace(hour=0, minute=0)
        boundary = boundary.astimezone(UTC)
        start = boundary + timedelta(seconds=3)
        end = boundary + step.width * 31 + timedelta(seconds=1)
        append_duckdb(
            ledger,
            [
                TelemetrySample(
                    1, at, State.PRINTING, None, nozzle, None, None, None, fan, None
                )
                for at, nozzle, fan in (
                    (boundary, 900, 100),
                    (start, 100, 25),
                    (start + timedelta(seconds=5), 200, 80),
                    (start + timedelta(minutes=1), 300, 50),
                    (start + timedelta(minutes=1, seconds=5), 500, None),
                    (end - timedelta(seconds=1), 0, 0),
                    (end, 900, 100),
                )
            ],
            None,
        )
        names = (SeriesName.NOZZLE, SeriesName.FAN)
        rolled = read_series(1, names, start, end, timezone, step)
        with connect(ledger) as engine:
            for resolution in Resolution:
                engine.execute(f"DROP TABLE {resolution.name_sql}")
        raw = read_series(1, names, start, end, timezone, step)

        assert isinstance(rolled, TelemetrySeries)
        assert rolled.tier is tier
        assert isinstance(raw, TelemetrySeries)
        assert raw.tier is SeriesTier.RAW
        assert rolled.t == raw.t
        assert rolled.coverage == raw.coverage
        assert rolled.series == raw.series
        gauge = raw.series[SeriesName.NOZZLE]
        assert isinstance(gauge, GaugeSeries)
        assert gauge.avg[0] == 275
        assert gauge.max[0] == 500
        assert gauge.n[0] == 4
        assert gauge.avg[-1] == 0
        assert raw.partial_last
        fan = raw.series[SeriesName.FAN]
        assert isinstance(fan, LastSeries)
        assert fan.last[0] == 50

    def test_combines_hourly_rollups_with_fractional_zone_edges(self, ledger):
        midnight = datetime(2026, 3, 29, 18, 15, tzinfo=UTC)
        start = midnight + timedelta(seconds=1)
        append_duckdb(
            ledger,
            [
                TelemetrySample(
                    1, at, State.IDLE, None, nozzle, None, None, None, fan, None
                )
                for at, nozzle, fan in (
                    (midnight, 500, 100),
                    (start, 100, 25),
                    (midnight + timedelta(minutes=1), 200, 30),
                    (midnight + timedelta(hours=1), 300, 50),
                    (midnight + timedelta(days=1), 500, 100),
                )
            ],
            None,
        )
        append_duckdb(
            ledger,
            [
                TelemetrySample(
                    1,
                    midnight + timedelta(hours=23, minutes=59),
                    State.IDLE,
                    None,
                    400,
                    None,
                    None,
                    None,
                    75,
                    None,
                )
            ],
            None,
        )
        result = read_series(
            1,
            (SeriesName.NOZZLE, SeriesName.FAN),
            start,
            midnight + timedelta(days=30),
            "Asia/Kathmandu",
            SeriesStep.DAY,
        )

        assert isinstance(result, TelemetrySeries)
        assert result.tier is SeriesTier.MINUTE
        gauge = result.series[SeriesName.NOZZLE]
        fan = result.series[SeriesName.FAN]
        assert isinstance(gauge, GaugeSeries)
        assert isinstance(fan, LastSeries)
        assert (gauge.n[0], gauge.avg[0], gauge.min[0], gauge.max[0], fan.last[0]) == (
            4,
            250,
            100,
            400,
            75,
        )

    def test_preserves_series_across_quarter_hour_rollup_backfill(self, ledger):
        midnight = datetime(2026, 3, 29, 18, 15, tzinfo=UTC)
        append_duckdb(
            ledger,
            [
                TelemetrySample(
                    1, midnight, State.IDLE, None, 200, None, None, None, None, None
                )
            ],
            None,
        )
        with connect(ledger) as engine:
            engine.execute(f"DROP TABLE {Resolution.QUARTER_HOUR.name_sql}")

        bounds = (midnight, midnight + timedelta(days=30))
        before = read_series(
            1, (SeriesName.NOZZLE,), *bounds, "Asia/Kathmandu", SeriesStep.DAY
        )
        append_duckdb(ledger, [], None)
        after = read_series(
            1, (SeriesName.NOZZLE,), *bounds, "Asia/Kathmandu", SeriesStep.DAY
        )

        assert isinstance(before, TelemetrySeries)
        assert isinstance(after, TelemetrySeries)
        assert before.tier is after.tier is SeriesTier.MINUTE
        assert before.coverage == after.coverage
        assert after.coverage[0].received == 1
        assert before.series == after.series

    def test_reports_the_committed_retention_cutoff(self, ledger):
        append_duckdb(ledger, [], 90, at=_START + timedelta(days=90))

        result = read_series(
            1,
            (SeriesName.NOZZLE,),
            _START - timedelta(seconds=5),
            _START + timedelta(seconds=5),
            "UTC",
            None,
        )

        assert isinstance(result, TelemetrySeries)
        assert result.retention_from == _START
        assert [
            (gap.starts_at, gap.ends_at, gap.reason.value) for gap in result.gaps
        ] == [
            (_START - timedelta(seconds=5), _START, "retention"),
            (_START, _START + timedelta(seconds=5), "no_data"),
        ]

    @pytest.mark.parametrize("cursor_index", [0, 2], ids=["exclusive", "empty-delta"])
    def test_returns_only_buckets_after_the_cursor(self, ledger, cursor_index):
        append_duckdb(ledger, [], None)
        start = _START
        end = start + timedelta(seconds=15)
        axis = [start + timedelta(seconds=5 * i) for i in range(3)]

        result = read_series(
            1, (SeriesName.NOZZLE,), start, end, "UTC", None, axis[cursor_index]
        )

        assert isinstance(result, TelemetrySeries)
        assert result.t == axis[cursor_index + 1 :]
        assert len(result.coverage) == len(result.t)
        assert [interval.starts_at for interval in result.state] == result.t[:1]

    def test_selects_the_latest_setpoint_in_a_minute_rollup(self, ledger):
        from app.modules.analytics.series import SetpointSeries

        append_duckdb(
            ledger,
            [
                TelemetrySample(
                    1,
                    _START + timedelta(seconds=seconds),
                    State.PRINTING,
                    None,
                    200,
                    60,
                    None,
                    None,
                    None,
                    None,
                    nozzle_target_c=target,
                )
                for seconds, target in ((0, 210), (5, 0), (10, None))
            ],
            None,
        )
        result = read_series(
            1,
            (SeriesName.NOZZLE_TARGET,),
            _START,
            _START + timedelta(hours=24),
            "UTC",
            None,
        )

        assert isinstance(result, TelemetrySeries)
        values = result.series[SeriesName.NOZZLE_TARGET]
        assert isinstance(values, SetpointSeries)
        assert values.last[0] == 0
        assert values.n[0] == 2

    def test_replaces_the_axis_when_the_automatic_step_changes(self, ledger):
        append_duckdb(ledger, [], None)
        result = read_series(
            1,
            (SeriesName.NOZZLE,),
            _START,
            _START + timedelta(hours=1, seconds=1),
            "UTC",
            None,
            _START + timedelta(minutes=45),
            SeriesStep.FIVE_SECONDS,
        )

        assert isinstance(result, TelemetrySeries)
        assert result.step is SeriesStep.FIFTEEN_SECONDS
        assert result.t[0] == _START
