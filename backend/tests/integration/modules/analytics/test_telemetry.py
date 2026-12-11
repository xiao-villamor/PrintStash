"""The DuckDB ledger is idempotent on a repeated sample occurrence."""

from datetime import UTC, datetime, timedelta

from app.core.telemetry_sampling import TelemetryInterval
from app.modules.analytics.duckdb_projection import connect
from app.modules.analytics.telemetry import append_duckdb, from_snapshot


class TestDuckDBTelemetry:
    def test_replay_preserves_a_single_sample(self, tmp_path):
        path = tmp_path / "analytics.duckdb"
        sample = from_snapshot(1, datetime(2026, 1, 1, tzinfo=UTC), None, None)

        append_duckdb(path, [sample], 90, interval=TelemetryInterval.SECONDS_5)
        append_duckdb(path, [sample], 90, interval=TelemetryInterval.SECONDS_5)

        with connect(path) as analytics:
            assert analytics.sql(
                "SELECT printer_id, state FROM printer_telemetry"
            ).fetchall() == [(1, "offline")]

    def test_prunes_samples_past_retention(self, tmp_path):
        path = tmp_path / "analytics.duckdb"
        earlier = datetime(2026, 1, 1, tzinfo=UTC)
        append_duckdb(
            path,
            [from_snapshot(1, earlier, None, None)],
            2,
            interval=TelemetryInterval.SECONDS_5,
        )

        append_duckdb(
            path,
            [from_snapshot(2, earlier + timedelta(days=3), None, None)],
            2,
            interval=TelemetryInterval.SECONDS_5,
        )

        with connect(path) as analytics:
            assert analytics.sql(
                "SELECT printer_id FROM printer_telemetry"
            ).fetchall() == [(2,)]


class TestTemperatureSeries:
    def test_preserves_temperature_series_fidelity(self, monkeypatch, tmp_path):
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
        append_duckdb(
            tmp_path / "analytics.duckdb",
            snapshots,
            90,
            interval=TelemetryInterval.SECONDS_5,
        )

        series = read_temperature_series(
            1, start, start + timedelta(hours=2), interval=TelemetryInterval.SECONDS_5
        )

        assert isinstance(series, TemperatureSeries)
        assert len(series.points) == 720
        assert (series.points[0].nozzle_min_c, series.points[0].nozzle_max_c) == (
            195,
            220,
        )
        assert not series.points[1].samples
        assert series.points[1].nozzle_min_c is None

    def test_rollup_preserves_peaks_with_a_partial_last_bucket(
        self, monkeypatch, tmp_path
    ):
        from dataclasses import replace

        from pydantic import SecretStr

        from app.core.config import _overlay
        from app.modules.analytics.telemetry import TelemetryPrinterState
        from app.modules.analytics.telemetry_series import (
            TemperatureSeries,
            read_temperature_series,
        )

        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        path = tmp_path / "analytics.duckdb"
        start = datetime(2026, 1, 1, tzinfo=UTC)
        record = replace(
            from_snapshot(1, start, None, None), state=TelemetryPrinterState.IDLE
        )
        end = start + timedelta(days=1, seconds=15)
        readings = [
            replace(record, nozzle_c=200),
            replace(record, sampled_at=start + timedelta(minutes=1), nozzle_c=240),
            replace(record, sampled_at=end - timedelta(seconds=5), nozzle_c=201),
            replace(record, sampled_at=end, nozzle_c=300),
        ]
        for reading in readings:
            append_duckdb(path, [reading], 90, interval=TelemetryInterval.SECONDS_5)
            append_duckdb(path, [reading], 90, interval=TelemetryInterval.SECONDS_5)

        series = read_temperature_series(
            1, start, end, interval=TelemetryInterval.SECONDS_5
        )

        assert isinstance(series, TemperatureSeries)
        assert len(series.points) <= 720
        first, last = series.points[0], series.points[-1]
        assert (first.samples, first.nozzle_min_c, first.nozzle_max_c) == (2, 200, 240)
        assert (last.samples, last.nozzle_max_c) == (1, 201)


class TestDuckDBLedgerPartitions:
    def test_drops_an_expired_month_without_removing_boundary_readings(self, tmp_path):
        from app.modules.analytics.duckdb_projection import connect

        path = tmp_path / "analytics.duckdb"
        for month in (1, 2, 3):
            sampled_at = datetime(2026, month, 20, tzinfo=UTC)
            append_duckdb(
                path,
                [from_snapshot(month, sampled_at, None, None)],
                None,
                interval=TelemetryInterval.SECONDS_5,
            )

        append_duckdb(
            path,
            [],
            35,
            at=datetime(2026, 3, 21, tzinfo=UTC),
            interval=TelemetryInterval.SECONDS_5,
        )

        with connect(path) as stored:
            assert stored.execute(
                "SELECT printer_id FROM printer_telemetry ORDER BY printer_id"
            ).fetchall() == [(2,), (3,)]
            assert (
                stored.execute(
                    "SELECT 1 FROM information_schema.tables WHERE table_name = 'printer_telemetry_202601'"
                ).fetchone()
                is None
            )

    def test_adopts_a_prepartition_ledger_in_place(self, tmp_path):
        from app.modules.analytics.duckdb_projection import connect
        from app.modules.analytics.layout import (
            TELEMETRY_LEDGER,
            physical_columns,
        )

        path = tmp_path / "analytics.duckdb"
        with connect(path) as stored:
            stored.execute(
                f"CREATE TABLE printer_telemetry ({physical_columns(TELEMETRY_LEDGER)})"
            )
            stored.execute(
                "INSERT INTO printer_telemetry (printer_id, sampled_at, state) VALUES (10, '2026-01-02', 'idle')"
            )
            stored.execute(
                "INSERT INTO printer_telemetry (printer_id, sampled_at, state) VALUES (11, '2026-02-02', 'printing')"
            )

        append_duckdb(path, [], None, interval=TelemetryInterval.SECONDS_5)

        with connect(path) as stored:
            assert stored.execute(
                "SELECT printer_id, state FROM printer_telemetry ORDER BY printer_id"
            ).fetchall() == [(10, "idle"), (11, "printing")]

    def test_rollup_excludes_readings_before_an_unaligned_start(
        self, monkeypatch, tmp_path
    ):
        from dataclasses import replace

        from pydantic import SecretStr

        from app.core.config import _overlay
        from app.modules.analytics.telemetry import TelemetryPrinterState
        from app.modules.analytics.telemetry_series import (
            TemperatureSeries,
            read_temperature_series,
        )

        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        at = datetime(2026, 1, 1, tzinfo=UTC)
        record = replace(
            from_snapshot(1, at, None, None), state=TelemetryPrinterState.IDLE
        )
        append_duckdb(
            tmp_path / "analytics.duckdb",
            [
                replace(record, nozzle_c=300),
                replace(record, sampled_at=at + timedelta(seconds=10), nozzle_c=210),
                replace(record, sampled_at=at + timedelta(minutes=1), nozzle_c=220),
            ],
            90,
            interval=TelemetryInterval.SECONDS_5,
        )

        start = at + timedelta(seconds=5)
        series = read_temperature_series(
            1,
            start,
            at + timedelta(days=1, seconds=15),
            interval=TelemetryInterval.SECONDS_5,
        )

        assert isinstance(series, TemperatureSeries)
        assert len(series.points) <= 720
        assert series.points[0].at == start
        assert (series.points[0].samples, series.points[0].nozzle_max_c) == (2, 220)

    def test_upgrades_partitioned_readings_with_nullable_setpoints(self, tmp_path):
        from app.modules.analytics.duckdb_projection import connect
        from app.modules.analytics.layout import TELEMETRY_LEDGER, physical_columns

        path = tmp_path / "analytics.duckdb"
        old_layout = physical_columns(TELEMETRY_LEDGER[:-2])
        with connect(path) as stored:
            stored.execute(f"CREATE TABLE printer_telemetry_schema ({old_layout})")
            stored.execute(f"CREATE TABLE printer_telemetry_202601 ({old_layout})")
            stored.execute(
                "INSERT INTO printer_telemetry_202601 (printer_id, sampled_at, state, nozzle_c) VALUES (10, '2026-01-02', 'idle', 27)"
            )
            stored.execute(
                "CREATE VIEW printer_telemetry AS SELECT * FROM printer_telemetry_202601"
            )

        append_duckdb(path, [], None, interval=TelemetryInterval.SECONDS_5)

        with connect(path) as stored:
            assert stored.execute(
                "SELECT printer_id, nozzle_c, nozzle_target_c, bed_target_c FROM printer_telemetry"
            ).fetchall() == [(10, 27, None, None)]
