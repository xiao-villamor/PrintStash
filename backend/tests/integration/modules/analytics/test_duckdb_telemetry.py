"""Recovery reads committed telemetry without preparing the ledger for writes."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.core.telemetry_sampling import TelemetryInterval
from app.modules.analytics.duckdb_projection import connect
from app.modules.analytics.duckdb_telemetry import (
    ensure_duckdb_ledger,
    first_recorded_at,
    recorded_printers,
)
from app.modules.analytics.telemetry import (
    append_duckdb,
    from_snapshot,
)


class TestLedgerRecovery:
    def test_selects_exact_occurrences_by_utc_month(self, tmp_path):
        path = tmp_path / "analytics.duckdb"
        midnight = datetime(2026, 2, 1, tzinfo=UTC)
        before = midnight - timedelta(seconds=5)
        append_duckdb(
            path,
            [
                from_snapshot(9, midnight, None, None),
                from_snapshot(4, before, None, None),
                from_snapshot(2, midnight, None, None),
            ],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )

        with connect(path) as engine:
            local = midnight.astimezone(timezone(timedelta(hours=-8)))
            assert recorded_printers(engine, local) == [2, 9]
            assert recorded_printers(engine, before) == [4]
            assert recorded_printers(engine, midnight.replace(month=3)) == []
            assert first_recorded_at(engine) == before

    def test_reads_an_unpartitioned_ledger_before_upgrade(self, tmp_path):
        with connect(tmp_path / "analytics.duckdb") as engine:
            engine.execute("""
                CREATE TABLE printer_telemetry AS
                SELECT * FROM (VALUES (7, TIMESTAMP '2026-02-01'),
                                      (3, TIMESTAMP '2026-01-31'))
                AS readings(printer_id, sampled_at)
            """)

            assert recorded_printers(engine, datetime(2026, 2, 1, tzinfo=UTC)) == [7]
            assert first_recorded_at(engine) == datetime(2026, 1, 31, tzinfo=UTC)
            assert engine.execute("SHOW TABLES").fetchall() == [("printer_telemetry",)]

    @pytest.mark.parametrize("empty_view", [False, True])
    def test_finds_no_commit_without_readings(self, tmp_path, empty_view):
        with connect(tmp_path / "analytics.duckdb") as engine:
            if empty_view:
                ensure_duckdb_ledger(engine)
            tables = engine.execute("SHOW TABLES").fetchall()

            assert recorded_printers(engine, datetime(2026, 1, 1, tzinfo=UTC)) == []
            assert first_recorded_at(engine) is None
            assert engine.execute("SHOW TABLES").fetchall() == tables
