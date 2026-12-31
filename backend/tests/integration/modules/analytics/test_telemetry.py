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

    def test_fleet_replay_keeps_the_first_value_for_each_slot(self, tmp_path):
        from dataclasses import replace

        from app.modules.analytics.telemetry import TelemetryPrinterState

        path = tmp_path / "analytics.duckdb"
        point = datetime(2026, 1, 31, 23, 59, 55, tzinfo=UTC)
        sample = replace(
            from_snapshot(1, point, None, None),
            state=TelemetryPrinterState.IDLE,
            nozzle_c=210.0,
        )
        other = replace(sample, nozzle_c=170.0)
        fleet = [replace(sample, printer_id=n) for n in range(1, 260)]
        later = point + timedelta(seconds=5)
        append_duckdb(path, [sample, other], 90, interval=TelemetryInterval.SECONDS_5)

        append_duckdb(
            path,
            [other, *reversed(fleet), replace(other, sampled_at=later)],
            90,
            interval=TelemetryInterval.SECONDS_30,
        )

        with connect(path) as analytics:
            assert analytics.execute("""
                SELECT count(*),sum(nozzle_c),sum(cadence_seconds)
                FROM printer_telemetry
            """).fetchone() == (260, 259 * 210 + 170, 259 * 30 + 5)
            assert analytics.execute("""
                SELECT samples, nozzle_c_last FROM telemetry_by_minute
                WHERE printer_id = 1 ORDER BY bucket
            """).fetchall() == [(1, 210.0), (6, 170.0)]

    def test_steady_fleet_sample_bounds_catalog_reads(self):
        import duckdb

        from app.modules.analytics.duckdb_telemetry import (
            ensure_duckdb_ledger,
            insert_duckdb_records,
        )
        from app.modules.analytics.rollups import refresh_duck_rollups
        from app.modules.analytics.telemetry import duckdb_record

        point = datetime(2026, 1, 1)
        batch = [
            duckdb_record(
                from_snapshot(i, point.replace(tzinfo=UTC), None, None),
                TelemetryInterval.SECONDS_5,
            )
            for i in range(1, 11)
        ]
        # Query logging belongs only to a disposable database. The application
        # locks its DuckDB configuration when opening the analytics store.
        with duckdb.connect(
            ":memory:", config={"threads": 1, "enable_external_access": False}
        ) as analytics:
            ensure_duckdb_ledger(analytics)
            refresh_duck_rollups(analytics, [])
            analytics.execute("CALL enable_logging('QueryLog', storage='memory')")
            ensure_duckdb_ledger(analytics)
            insert_duckdb_records(analytics, batch)
            refresh_duck_rollups(analytics, [(row[0], row[1]) for row in batch])
            analytics.execute("CALL disable_logging()")

            count = analytics.execute(
                "SELECT count(*) FROM duckdb_logs WHERE message ILIKE '%information_schema.columns%'"
            ).fetchone()
            assert count is not None
            assert 0 < count[0] <= 4

    def test_retention_limits_each_read_to_nearby_buckets(self, tmp_path):
        from dataclasses import replace

        from app.modules.analytics.duckdb_state_rollups import STATE_ROLLUP_TABLE
        from app.modules.analytics.rollups import (
            Resolution,
            rebuild_duck_rollups,
            refresh_duck_rollups,
        )
        from app.modules.analytics.telemetry import TelemetryPrinterState

        path = tmp_path / "retained.duckdb"
        edge = datetime(2026, 1, 31, 23, 59, 45, tzinfo=UTC)
        now = edge + timedelta(days=90)
        sample = replace(
            from_snapshot(1, edge, None, None),
            state=TelemetryPrinterState.PRINTING,
            nozzle_c=200,
        )
        # The old sample reaches across the hour. The late reading will
        # refresh some of the very same buckets that expiration touched.
        old = replace(sample, sampled_at=edge - timedelta(seconds=5), nozzle_c=180)
        middle = replace(sample, sampled_at=edge + timedelta(days=15))
        append_duckdb(
            path, [old, sample, middle], 90, interval=TelemetryInterval.SECONDS_30
        )
        current = replace(sample, sampled_at=now)
        late = replace(sample, sampled_at=edge + timedelta(seconds=5), nozzle_c=215)
        append_duckdb(path, [late, current], 90, interval=TelemetryInterval.SECONDS_30)

        tables = {r.name_sql for r in Resolution} | {STATE_ROLLUP_TABLE}
        with connect(path) as analytics:

            def snapshot():
                return {
                    name: analytics.execute(
                        f"SELECT * FROM {name} ORDER BY ALL"
                    ).fetchall()
                    for name in tables
                }

            actual = snapshot()
            assert all(actual.values())
            assert analytics.execute(
                "SELECT nozzle_c FROM printer_telemetry ORDER BY sampled_at"
            ).fetchall() == [(200,), (215,), (200,), (200,)]
            rebuild_duck_rollups(analytics)
            assert snapshot() == actual

            # Record the time ranges sent to DuckDB, keeping its real joins,
            # state spans and read-after-write checks. A single range between
            # both ends forces scans of months that cannot affect the result.
            spans = {}

            class Reads:
                def execute(self, query, params=None):
                    sql = query.split()
                    if sql[:2] == ["INSERT", "INTO"] and sql[2] in tables:
                        bound = (
                            params["buckets"] if isinstance(params, dict) else params
                        )
                        dates = [v for v in bound if isinstance(v, datetime)]
                        spans.setdefault(sql[2], []).append((min(dates), max(dates)))
                    return analytics.execute(query, params)

            refresh_duck_rollups(
                Reads(),
                [(1, s.sampled_at.replace(tzinfo=None)) for s in (late, current)],
                edge.replace(tzinfo=None),
            )
            assert spans.keys() == tables
            for intervals in spans.values():
                assert all(
                    end - start <= timedelta(hours=1) for start, end in intervals
                )
            assert snapshot() == actual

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
