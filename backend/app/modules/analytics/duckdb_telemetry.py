"""Store the embedded telemetry ledger in calendar-month partitions."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime

from app.modules.analytics.layout import TELEMETRY_LEDGER, Dialect, physical_columns

_RAW = "printer_telemetry"
_TEMPLATE = "printer_telemetry_schema"
_LEGACY = "printer_telemetry_unpartitioned"
_COLUMNS = ", ".join(column.name for column in TELEMETRY_LEDGER)
_PLACEHOLDERS = ", ".join("?" for _ in TELEMETRY_LEDGER)


def _month_table(at: datetime) -> str:
    return f"{_RAW}_{at.year:04d}{at.month:02d}"


def _partitions(engine) -> set[str]:
    return {
        name
        for (name,) in engine.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'main' AND table_type = 'BASE TABLE' "
            "AND regexp_full_match(table_name, 'printer_telemetry_[0-9]{6}')"
        ).fetchall()
    }


def _create_partition(engine, table: str) -> None:
    engine.execute(f"""
        CREATE TABLE IF NOT EXISTS {table} (
            {physical_columns(TELEMETRY_LEDGER, Dialect.DUCKDB)},
            CHECK (state IN ('printing', 'idle', 'paused', 'offline')),
            PRIMARY KEY (printer_id, sampled_at)
        )
    """)


def _replace_view(engine, partitions: set[str]) -> None:
    if partitions:
        source = " UNION ALL ".join(
            f"SELECT {_COLUMNS} FROM {name}" for name in sorted(partitions)
        )
    else:
        source = f"SELECT {_COLUMNS} FROM {_TEMPLATE} WHERE FALSE"
    engine.execute(f"CREATE OR REPLACE VIEW {_RAW} AS {source}")


def ensure_duckdb_ledger(engine) -> None:
    kind = engine.execute(
        "SELECT table_type FROM information_schema.tables "
        "WHERE table_schema = 'main' AND table_name = ?",
        [_RAW],
    ).fetchone()
    if kind is not None and kind[0] == "VIEW":
        return
    _create_partition(engine, _TEMPLATE)
    partitions = _partitions(engine)
    if kind is not None:
        engine.execute(f"ALTER TABLE {_RAW} RENAME TO {_LEGACY}")
        months = engine.execute(
            f"SELECT DISTINCT date_trunc('month', sampled_at) FROM {_LEGACY} ORDER BY 1"
        ).fetchall()
        for (start,) in months:
            table = _month_table(start)
            _create_partition(engine, table)
            engine.execute(
                f"INSERT INTO {table} ({_COLUMNS}) SELECT {_COLUMNS} FROM {_LEGACY} "
                "WHERE sampled_at >= ? AND sampled_at < ?::TIMESTAMP + INTERVAL 1 MONTH "
                "ORDER BY printer_id, sampled_at ON CONFLICT DO NOTHING",
                [start, start],
            )
            partitions.add(table)
        engine.execute(f"DROP TABLE {_LEGACY}")
    _replace_view(engine, partitions)


def insert_duckdb_records(engine, records: Sequence[tuple]) -> None:
    grouped: dict[str, list[tuple]] = defaultdict(list)
    for record in records:
        grouped[_month_table(record[1])].append(record)
    partitions = _partitions(engine)
    new = grouped.keys() - partitions
    for table, rows in grouped.items():
        if table in new:
            _create_partition(engine, table)
        engine.executemany(
            f"INSERT INTO {table} ({_COLUMNS}) VALUES ({_PLACEHOLDERS}) ON CONFLICT DO NOTHING",
            sorted(rows, key=lambda row: (row[0], row[1])),
        )
    if new:
        _replace_view(engine, partitions | new)


def prune_duckdb_records(engine, cutoff: datetime) -> None:
    boundary = _month_table(cutoff)
    partitions = _partitions(engine)
    expired = {table for table in partitions if table < boundary}
    if expired:
        _replace_view(engine, partitions - expired)
        for table in sorted(expired):
            engine.execute(f"DROP TABLE {table}")
    if boundary in partitions:
        engine.execute(f"DELETE FROM {boundary} WHERE sampled_at < ?", [cutoff])


def clear_duckdb_ledger(engine) -> None:
    partitions = _partitions(engine)
    _replace_view(engine, set())
    for table in sorted(partitions):
        engine.execute(f"DROP TABLE {table}")
