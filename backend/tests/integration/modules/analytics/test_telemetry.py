"""The DuckDB ledger is idempotent on a repeated sample occurrence."""

from datetime import UTC, datetime, timedelta

from app.modules.analytics.duckdb_projection import connect
from app.modules.analytics.telemetry import append_duckdb, from_snapshot


class TestDuckDBTelemetry:
    def test_replay_preserves_a_single_sample(self, tmp_path):
        path = tmp_path / "analytics.duckdb"
        sample = from_snapshot(1, datetime(2026, 1, 1, tzinfo=UTC), None, None)

        append_duckdb(path, [sample], 90)
        append_duckdb(path, [sample], 90)

        with connect(path) as analytics:
            assert analytics.sql(
                "SELECT printer_id, state FROM printer_telemetry"
            ).fetchall() == [(1, "offline")]

    def test_prunes_samples_past_retention(self, tmp_path):
        path = tmp_path / "analytics.duckdb"
        earlier = datetime(2026, 1, 1, tzinfo=UTC)
        append_duckdb(path, [from_snapshot(1, earlier, None, None)], 2)

        append_duckdb(
            path, [from_snapshot(2, earlier + timedelta(days=3), None, None)], 2
        )

        with connect(path) as analytics:
            assert analytics.sql(
                "SELECT printer_id FROM printer_telemetry"
            ).fetchall() == [(2,)]


class TestTemperatureSeries:
    def test_preserves_peaks_and_missing_buckets(self, monkeypatch, tmp_path):
        from printstash_core.printers.models import PrinterSnapshot, TemperatureSnapshot
        from pydantic import SecretStr

        from app.core.config import _overlay
        from app.modules.analytics.telemetry_series import (
            TemperatureSeries,
            read_temperature_series,
        )

        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        start = datetime(2026, 1, 1, tzinfo=UTC)
        snapshots = [
            from_snapshot(
                1,
                start,
                PrinterSnapshot(temperatures={"extruder": TemperatureSnapshot(195)}),
                None,
            ),
            from_snapshot(
                1,
                start + timedelta(seconds=5),
                PrinterSnapshot(temperatures={"extruder": TemperatureSnapshot(220)}),
                None,
            ),
            from_snapshot(1, start + timedelta(seconds=15), None, None),
        ]
        append_duckdb(tmp_path / "analytics.duckdb", snapshots, 90)

        series = read_temperature_series(1, start, start + timedelta(hours=2))

        assert isinstance(series, TemperatureSeries)
        assert len(series.points) == 720
        assert (series.points[0].nozzle_min_c, series.points[0].nozzle_max_c) == (
            195,
            220,
        )
        assert not series.points[1].samples
        assert series.points[1].nozzle_min_c is None
