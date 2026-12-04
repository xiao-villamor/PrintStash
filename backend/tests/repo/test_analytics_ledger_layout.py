"""Telemetry ledger changes may append nullable columns to the v1 layout."""

from app.modules.analytics.layout import TELEMETRY_LEDGER


class TestTelemetryLedgerLayout:
    def test_preserves_v1_columns_in_both_engines(self):
        names = (
            "printer_id",
            "sampled_at",
            "state",
            "print_job_id",
            "nozzle_c",
            "bed_c",
            "chamber_c",
            "progress",
            "fan",
            "speed",
        )
        duckdb = ("BIGINT", "TIMESTAMP", "VARCHAR", "BIGINT", *("DOUBLE",) * 6)
        clickhouse = (
            "Int64",
            "DateTime64(6, 'UTC')",
            "Enum8('printing' = 1, 'idle' = 2, 'paused' = 3, 'offline' = 4)",
            "Int64",
            *("Float64",) * 6,
        )
        baseline = tuple(
            zip(
                names,
                duckdb,
                clickhouse,
                (False, False, False, *(True,) * 7),
                strict=True,
            )
        )

        assert (
            tuple(
                (column.name, column.duckdb, column.clickhouse, column.nullable)
                for column in TELEMETRY_LEDGER[: len(baseline)]
            )
            == baseline
        )

    def test_appended_columns_are_nullable(self):
        assert all(column.nullable for column in TELEMETRY_LEDGER[10:])
