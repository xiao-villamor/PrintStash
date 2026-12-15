"""UTC telemetry aggregates derived from the append-only raw ledger."""

from collections.abc import Sequence
from datetime import datetime
from enum import IntEnum

from app.modules.analytics.duckdb_state_rollups import (
    rebuild_state_rollups,
    refresh_state_rollups,
)
from app.modules.analytics.duckdb_telemetry import (
    has_telemetry_target,
    rollup_batches,
    sample_seconds,
)
from app.modules.analytics.layout import SAMPLE_SECONDS, TELEMETRY_TARGET_COLUMNS

_COLUMNS = (
    "nozzle_c",
    "bed_c",
    "chamber_c",
    "progress",
    "fan",
    "speed",
    *TELEMETRY_TARGET_COLUMNS,
)


class Resolution(IntEnum):
    MINUTE = 60
    QUARTER_HOUR = 900
    HOUR = 3600

    @property
    def name_sql(self) -> str:
        return f"telemetry_by_{self.name.lower()}"

    def floor(self, point: datetime) -> datetime:
        minutes = int(self) // 60
        return point.replace(
            minute=point.minute // minutes * minutes, second=0, microsecond=0
        )

    @property
    def duck_bucket(self) -> str:
        return f"time_bucket(INTERVAL {int(self)} SECOND, sampled_at)"


# The public tiers predate the quarter-hour table. It supplies complete
# windows inside a minute-tier response without changing the boundary contract.
PUBLIC_RESOLUTIONS = (Resolution.HOUR, Resolution.MINUTE)


def _duck_aggregates(engine) -> str:
    # ``samples`` counts the 5-second coverage slots the bucket's samples cover,
    # which is the sample count for rows taken every 5 seconds.
    fields = [f"sum({sample_seconds(engine)} // {SAMPLE_SECONDS}) AS samples"]
    for column in _COLUMNS:
        for fn in ("sum", "count", "min", "max"):
            fields.append(f"{fn}({column}) AS {column}_{fn}")
        fields.append(f"arg_max({column}, sampled_at) AS {column}_last")
    return ", ".join(fields)


def duck_rollup_levels(engine) -> tuple[Resolution, ...]:
    tables = {
        name
        for (name,) in engine.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'main' AND table_name IN (?, ?, ?)",
            [level.name_sql for level in Resolution],
        ).fetchall()
    }
    return tuple(level for level in reversed(Resolution) if level.name_sql in tables)


def duck_rollups_exist(engine) -> bool:
    existing = duck_rollup_levels(engine)
    return all(level in existing for level in PUBLIC_RESOLUTIONS)


def _rebuild_duck_rollup(engine, level: Resolution) -> None:
    engine.execute(f"DROP TABLE IF EXISTS {level.name_sql}")
    engine.execute(f"""
        CREATE TABLE {level.name_sql} AS
        SELECT printer_id, {level.duck_bucket} AS bucket, {_duck_aggregates(engine)}
        FROM printer_telemetry WHERE state != 'offline'
        GROUP BY printer_id, bucket ORDER BY printer_id, bucket
    """)
    engine.execute(f"ALTER TABLE {level.name_sql} ADD PRIMARY KEY (printer_id, bucket)")


def rebuild_duck_rollups(engine) -> None:
    for level in Resolution:
        _rebuild_duck_rollup(engine, level)
    rebuild_state_rollups(engine)


def refresh_duck_rollups(
    engine, sampled: Sequence[tuple[int, datetime]], cutoff: datetime | None = None
) -> None:
    existing = duck_rollup_levels(engine)
    if not all(
        level in existing for level in PUBLIC_RESOLUTIONS
    ) or not has_telemetry_target(
        engine, Resolution.MINUTE.name_sql, "nozzle_target_c_last"
    ):
        rebuild_duck_rollups(engine)
        return
    aggregates = _duck_aggregates(engine)
    for level in Resolution:
        if level not in existing:
            _rebuild_duck_rollup(engine, level)
            continue
        keys = {(printer_id, level.floor(at)) for printer_id, at in sampled}
        boundary = None
        if cutoff is not None:
            boundary = level.floor(cutoff)
            engine.execute(f"DELETE FROM {level.name_sql} WHERE bucket < ?", [boundary])
            affected = engine.execute(
                f"SELECT printer_id FROM {level.name_sql} WHERE bucket = ?", [boundary]
            ).fetchall()
            keys.update((printer_id, boundary) for (printer_id,) in affected)
        for selected in rollup_batches(keys, retained_through=boundary):
            bindings = [value for pair in selected for value in pair]
            placeholders = ", ".join("(?, ?::TIMESTAMP)" for _ in selected)
            engine.execute(
                f"DELETE FROM {level.name_sql} WHERE (printer_id, bucket) IN "
                f"(SELECT * FROM (VALUES {placeholders}))",
                bindings,
            )
            engine.execute(
                f"""
                INSERT INTO {level.name_sql}
                SELECT source.printer_id, buckets.bucket, {aggregates}
                FROM printer_telemetry AS source
                JOIN (VALUES {placeholders}) AS buckets(printer_id, bucket)
                  ON source.printer_id = buckets.printer_id
                 AND source.sampled_at >= buckets.bucket
                 AND source.sampled_at < buckets.bucket + INTERVAL {int(level)} SECOND
                WHERE state != 'offline'
                GROUP BY source.printer_id, buckets.bucket
                """,
                bindings,
            )
    refresh_state_rollups(engine, sampled, cutoff)
