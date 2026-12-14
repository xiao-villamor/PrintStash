"""Store the embedded telemetry ledger in calendar-month partitions."""

from collections import defaultdict
from collections.abc import Iterator, Sequence
from datetime import datetime
from itertools import batched

from app.core.telemetry_sampling import LEGACY_SAMPLE_SECONDS
from app.modules.analytics.layout import (
    TELEMETRY_LEDGER,
    TELEMETRY_TARGET_COLUMNS,
    physical_columns,
)

_RAW = "printer_telemetry"
_TEMPLATE = "printer_telemetry_schema"
_LEGACY = "printer_telemetry_unpartitioned"
_COLUMNS = ", ".join(column.name for column in TELEMETRY_LEDGER)
_ROW = "(" + ", ".join("?" for _ in TELEMETRY_LEDGER) + ")"
# A live fleet usually fits in one statement. Bound the number of parameters
# for large restores without splitting the enclosing transaction.
_INSERT_ROWS = 128


# Columns added to the ledger after its first release, with their types. A
# partition written before one was added gains it as NULL on the next write.
_ADDED_COLUMNS = {
    **{column: "DOUBLE" for column in TELEMETRY_TARGET_COLUMNS},
    "cadence_seconds": "INTEGER",
}


def has_telemetry_target(engine, table: str, column: str = "nozzle_target_c") -> bool:
    return (
        engine.execute(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = 'main' AND table_name = ? AND column_name = ?",
            [table, column],
        ).fetchone()
        is not None
    )


def _missing_columns(engine, table: str) -> list[str]:
    present = {
        name
        for (name,) in engine.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'main' AND table_name = ?",
            [table],
        ).fetchall()
    }
    return [column for column in _ADDED_COLUMNS if column not in present]


def ledger_projection(engine, table: str) -> str:
    missing = _missing_columns(engine, table)
    return ", ".join(
        f"NULL::{_ADDED_COLUMNS[column.name]} AS {column.name}"
        if column.name in missing
        else column.name
        for column in TELEMETRY_LEDGER
    )


def sample_seconds(engine, alias: str = "") -> str:
    """SQL for how long each ledger row covers, for rows of any age.

    A ledger no write has touched since the upgrade has no interval column
    yet; every row in it was sampled every 5 seconds.
    """
    if has_telemetry_target(engine, _RAW, "cadence_seconds"):
        return f"coalesce({alias}cadence_seconds, {LEGACY_SAMPLE_SECONDS})"
    return str(LEGACY_SAMPLE_SECONDS)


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


def duckdb_ledger_months(engine) -> tuple[datetime, ...]:
    return tuple(
        datetime.strptime(name.removeprefix(f"{_RAW}_"), "%Y%m")
        for name in sorted(_partitions(engine))
    )


def _create_partition(engine, table: str) -> None:
    engine.execute(f"""
        CREATE TABLE IF NOT EXISTS {table} (
            {physical_columns(TELEMETRY_LEDGER)},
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
        missing = _missing_columns(engine, _TEMPLATE)
        if missing:
            partitions = _partitions(engine)
            for table in sorted(partitions | {_TEMPLATE}):
                for column in missing:
                    engine.execute(
                        f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS "
                        f"{column} {_ADDED_COLUMNS[column]}"
                    )
            _replace_view(engine, partitions)
        return
    _create_partition(engine, _TEMPLATE)
    partitions = _partitions(engine)
    if kind is not None:
        engine.execute(f"ALTER TABLE {_RAW} RENAME TO {_LEGACY}")
        projection = ledger_projection(engine, _LEGACY)
        months = engine.execute(
            f"SELECT DISTINCT date_trunc('month', sampled_at) FROM {_LEGACY} ORDER BY 1"
        ).fetchall()
        for (start,) in months:
            table = _month_table(start)
            _create_partition(engine, table)
            engine.execute(
                f"INSERT INTO {table} ({_COLUMNS}) SELECT {projection} FROM {_LEGACY} "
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
        ordered = sorted(rows, key=lambda row: (row[0], row[1]))
        for batch in batched(ordered, _INSERT_ROWS, strict=False):
            # Replays of the same key must keep the first reading, including
            # when a batch contains two different values for that key.
            if len({row[:2] for row in batch}) != len(batch):
                engine.executemany(
                    f"INSERT INTO {table} ({_COLUMNS}) VALUES {_ROW} ON CONFLICT DO NOTHING",
                    batch,
                )
                continue
            placeholders = ", ".join([_ROW] * len(batch))
            engine.execute(
                f"INSERT INTO {table} ({_COLUMNS}) VALUES {placeholders} ON CONFLICT DO NOTHING",
                [value for row in batch for value in row],
            )
    if new:
        _replace_view(engine, partitions | new)


def rollup_batches(
    keys: set[tuple[int, datetime]], *, retained_through: datetime | None
) -> Iterator[list[tuple[int, datetime]]]:
    """Keep the retention boundary separate from the new readings.

    DuckDB can skip partitions outside a join's time range. Joining both
    ends at once can read the entire history to refresh just two buckets.
    Partition the final set so a late reading is still applied exactly once.
    """
    if retained_through is not None:
        retained = {key for key in keys if key[1] <= retained_through}
        if retained:
            yield sorted(retained)
            keys = keys - retained
    if keys:
        yield sorted(keys)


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
