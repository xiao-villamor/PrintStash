"""DuckDB rollups and raw samples produce the same public series."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.core.telemetry_sampling import TelemetryInterval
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
                    1, at, State.PRINTING, None, nozzle, None, None, None, fan, speed
                )
                for at, nozzle, fan, speed in (
                    (boundary, 900, 1.0, 1.0),
                    (start, 100, 0.25, 1.0),
                    (start + timedelta(seconds=5), 200, 0.8, 1.24),
                    (start + timedelta(minutes=1), 300, 0.5, 1.66),
                    (start + timedelta(minutes=1, seconds=5), 500, None, None),
                    (end - timedelta(seconds=1), 0, 0, 0),
                    (end, 900, 1.0, 1.0),
                )
            ],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )
        names = (SeriesName.NOZZLE, SeriesName.FAN, SeriesName.SPEED)
        rolled = read_series(
            1, names, start, end, timezone, step, interval=TelemetryInterval.SECONDS_5
        )
        with connect(ledger) as engine:
            for resolution in Resolution:
                engine.execute(f"DROP TABLE {resolution.name_sql}")
        raw = read_series(
            1, names, start, end, timezone, step, interval=TelemetryInterval.SECONDS_5
        )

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
        speed = raw.series[SeriesName.SPEED]
        assert isinstance(speed, LastSeries)
        assert speed.last[0] == 166
        assert speed.last[-1] == 0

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
                    (midnight, 500, 1),
                    (start, 100, 0.25),
                    (midnight + timedelta(minutes=1), 200, 0.30),
                    (midnight + timedelta(hours=1), 300, 0.5),
                    (midnight + timedelta(days=1), 500, 1),
                )
            ],
            None,
            interval=TelemetryInterval.SECONDS_5,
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
                    0.75,
                    None,
                )
            ],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )
        result = read_series(
            1,
            (SeriesName.NOZZLE, SeriesName.FAN),
            start,
            midnight + timedelta(days=30),
            "Asia/Kathmandu",
            SeriesStep.DAY,
            interval=TelemetryInterval.SECONDS_5,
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
            interval=TelemetryInterval.SECONDS_5,
        )
        with connect(ledger) as engine:
            engine.execute(f"DROP TABLE {Resolution.QUARTER_HOUR.name_sql}")

        bounds = (midnight, midnight + timedelta(days=30))
        before = read_series(
            1,
            (SeriesName.NOZZLE,),
            *bounds,
            "Asia/Kathmandu",
            SeriesStep.DAY,
            interval=TelemetryInterval.SECONDS_5,
        )
        append_duckdb(ledger, [], None, interval=TelemetryInterval.SECONDS_5)
        after = read_series(
            1,
            (SeriesName.NOZZLE,),
            *bounds,
            "Asia/Kathmandu",
            SeriesStep.DAY,
            interval=TelemetryInterval.SECONDS_5,
        )

        assert isinstance(before, TelemetrySeries)
        assert isinstance(after, TelemetrySeries)
        assert before.tier is after.tier is SeriesTier.MINUTE
        assert before.coverage == after.coverage
        assert after.coverage[0].received == 1
        assert before.series == after.series

    def test_reports_the_committed_retention_cutoff(self, ledger):
        append_duckdb(
            ledger,
            [],
            90,
            at=_START + timedelta(days=90),
            interval=TelemetryInterval.SECONDS_5,
        )

        result = read_series(
            1,
            (SeriesName.NOZZLE,),
            _START - timedelta(seconds=5),
            _START + timedelta(seconds=5),
            "UTC",
            None,
            interval=TelemetryInterval.SECONDS_5,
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
        append_duckdb(ledger, [], None, interval=TelemetryInterval.SECONDS_5)
        start = _START
        end = start + timedelta(seconds=15)
        axis = [start + timedelta(seconds=5 * i) for i in range(3)]

        result = read_series(
            1,
            (SeriesName.NOZZLE,),
            start,
            end,
            "UTC",
            None,
            axis[cursor_index],
            interval=TelemetryInterval.SECONDS_5,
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
            interval=TelemetryInterval.SECONDS_5,
        )
        result = read_series(
            1,
            (SeriesName.NOZZLE_TARGET,),
            _START,
            _START + timedelta(hours=24),
            "UTC",
            None,
            interval=TelemetryInterval.SECONDS_5,
        )

        assert isinstance(result, TelemetrySeries)
        values = result.series[SeriesName.NOZZLE_TARGET]
        assert isinstance(values, SetpointSeries)
        assert values.last[0] == 0
        assert values.n[0] == 2

    def test_replaces_the_axis_when_the_automatic_step_changes(self, ledger):
        append_duckdb(ledger, [], None, interval=TelemetryInterval.SECONDS_5)
        result = read_series(
            1,
            (SeriesName.NOZZLE,),
            _START,
            _START + timedelta(hours=1, seconds=1),
            "UTC",
            None,
            _START + timedelta(minutes=45),
            SeriesStep.FIVE_SECONDS,
            interval=TelemetryInterval.SECONDS_5,
        )

        assert isinstance(result, TelemetrySeries)
        assert result.step is SeriesStep.FIFTEEN_SECONDS
        assert result.t[0] == _START


class TestSamplingIntervals:
    """Coverage and the automatic step follow the interval samples were taken at."""

    def test_short_buckets_share_coverage_without_repeating_readings(self, ledger):
        append_duckdb(
            ledger,
            [TelemetrySample(1, _START, State.PRINTING, None, 200, *(None,) * 5)],
            None,
            interval=TelemetryInterval.SECONDS_30,
        )
        result = read_series(
            1,
            (SeriesName.NOZZLE,),
            _START,
            _START + timedelta(minutes=3),
            "UTC",
            SeriesStep.FIVE_SECONDS,
            interval=TelemetryInterval.SECONDS_30,
        )

        assert isinstance(result, TelemetrySeries)
        assert [(c.received, c.expected) for c in result.coverage[:7]] == [
            (1, 1)
        ] * 6 + [(0, 1)]
        assert result.series[SeriesName.NOZZLE].n[:7] == [1, 0, 0, 0, 0, 0, 0]

    def test_clipped_coverage_stops_at_offline_transition(self, ledger):
        append_duckdb(
            ledger,
            [
                TelemetrySample(1, _START, State.IDLE, None, *(None,) * 6),
                TelemetrySample(
                    1, _START + timedelta(seconds=20), State.OFFLINE, None, *(None,) * 6
                ),
            ],
            None,
            interval=TelemetryInterval.SECONDS_30,
        )
        result = read_series(
            1,
            (SeriesName.NOZZLE,),
            _START + timedelta(seconds=8),
            _START + timedelta(minutes=16),
            "UTC",
            SeriesStep.THIRTY_SECONDS,
            interval=TelemetryInterval.SECONDS_30,
        )

        assert isinstance(result, TelemetrySeries)
        assert [(c.received, c.expected) for c in result.coverage[:3]] == [
            (3, 5),
            (0, 6),
            (0, 6),
        ]

    def test_cadence_change_counts_only_elapsed_online_time(self, ledger):
        for second, interval in [
            (0, TelemetryInterval.SECONDS_60),
            (15, TelemetryInterval.SECONDS_5),
        ]:
            append_duckdb(
                ledger,
                [
                    TelemetrySample(
                        1,
                        _START + timedelta(seconds=second),
                        State.IDLE,
                        None,
                        *(None,) * 6,
                    )
                ],
                None,
                interval=interval,
            )

        result = read_series(
            1,
            (SeriesName.NOZZLE,),
            _START,
            _START + timedelta(minutes=31),
            "UTC",
            SeriesStep.MINUTE,
            interval=TelemetryInterval.SECONDS_5,
        )

        assert isinstance(result, TelemetrySeries)
        assert (result.coverage[0].received, result.coverage[0].expected) == (4, 12)

    @pytest.mark.parametrize("rolled", [True, False], ids=["rollups", "raw"])
    def test_a_minute_sampled_every_30_seconds_is_fully_covered(self, ledger, rolled):
        start = _START
        end = start + timedelta(minutes=31)
        append_duckdb(
            ledger,
            [
                TelemetrySample(
                    1,
                    start + timedelta(seconds=30 * index),
                    State.PRINTING,
                    None,
                    200,
                    *(None,) * 5,
                )
                for index in range(62)
            ],
            None,
            interval=TelemetryInterval.SECONDS_30,
        )
        if not rolled:
            with connect(ledger) as engine:
                for resolution in Resolution:
                    engine.execute(f"DROP TABLE {resolution.name_sql}")

        result = read_series(
            1,
            (SeriesName.NOZZLE,),
            start,
            end,
            "UTC",
            SeriesStep.MINUTE,
            interval=TelemetryInterval.SECONDS_30,
        )

        assert isinstance(result, TelemetrySeries)
        assert {(c.received, c.expected) for c in result.coverage[:-1]} == {(12, 12)}

    @pytest.mark.parametrize(
        ("interval", "step"),
        [
            (TelemetryInterval.SECONDS_5, SeriesStep.FIVE_SECONDS),
            (TelemetryInterval.SECONDS_15, SeriesStep.FIFTEEN_SECONDS),
            (TelemetryInterval.SECONDS_30, SeriesStep.THIRTY_SECONDS),
            (TelemetryInterval.SECONDS_60, SeriesStep.MINUTE),
        ],
    )
    def test_the_automatic_step_is_never_shorter_than_the_interval(
        self, ledger, interval, step
    ):
        append_duckdb(
            ledger,
            [TelemetrySample(1, _START, State.PRINTING, None, *(None,) * 6)],
            None,
            interval=interval,
        )

        result = read_series(
            1,
            (SeriesName.NOZZLE,),
            _START,
            _START + timedelta(minutes=10),
            "UTC",
            None,
            interval=interval,
        )

        assert isinstance(result, TelemetrySeries)
        assert result.step is step
