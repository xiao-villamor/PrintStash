"""UTC telemetry aggregates derived from the append-only raw ledger."""

from collections.abc import Sequence
from datetime import datetime
from enum import IntEnum

from app.modules.analytics.duckdb_state_rollups import (
    rebuild_state_rollups,
    refresh_state_rollups,
)
from app.modules.analytics.duckdb_telemetry import has_telemetry_target
from app.modules.analytics.layout import TELEMETRY_TARGET_COLUMNS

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
    HOUR = 3600

    @property
    def name_sql(self) -> str:
        return f"telemetry_by_{self.name.lower()}"

    def floor(self, point: datetime) -> datetime:
        point = point.replace(second=0, microsecond=0)
        return point if self is Resolution.MINUTE else point.replace(minute=0)

    @property
    def duck_bucket(self) -> str:
        return f"date_trunc('{self.name.lower()}', sampled_at)"


def _duck_aggregates() -> str:
    fields = ["count(*) AS samples"]
    for column in _COLUMNS:
        for fn in ("sum", "count", "min", "max"):
            fields.append(f"{fn}({column}) AS {column}_{fn}")
        fields.append(f"arg_max({column}, sampled_at) AS {column}_last")
    return ", ".join(fields)


def duck_rollups_exist(engine) -> bool:
    return engine.execute(
        "SELECT count(DISTINCT table_name) FROM information_schema.tables "
        "WHERE table_schema = 'main' AND table_name IN (?, ?)",
        [level.name_sql for level in Resolution],
    ).fetchall()[0][0] == len(Resolution)


def rebuild_duck_rollups(engine) -> None:
    for level in Resolution:
        engine.execute(f"DROP TABLE IF EXISTS {level.name_sql}")
        engine.execute(f"""
            CREATE TABLE {level.name_sql} AS
            SELECT printer_id, {level.duck_bucket} AS bucket, {_duck_aggregates()}
            FROM printer_telemetry WHERE state != 'offline'
            GROUP BY printer_id, bucket ORDER BY printer_id, bucket
        """)
        engine.execute(
            f"ALTER TABLE {level.name_sql} ADD PRIMARY KEY (printer_id, bucket)"
        )
    rebuild_state_rollups(engine)


def refresh_duck_rollups(
    engine, sampled: Sequence[tuple[int, datetime]], cutoff: datetime | None = None
) -> None:
    if not duck_rollups_exist(engine) or not has_telemetry_target(
        engine, Resolution.MINUTE.name_sql, "nozzle_target_c_last"
    ):
        rebuild_duck_rollups(engine)
        return
    for level in Resolution:
        keys = {(printer_id, level.floor(at)) for printer_id, at in sampled}
        if cutoff is not None:
            boundary = level.floor(cutoff)
            engine.execute(f"DELETE FROM {level.name_sql} WHERE bucket < ?", [boundary])
            affected = engine.execute(
                f"SELECT printer_id FROM {level.name_sql} WHERE bucket = ?", [boundary]
            ).fetchall()
            keys.update((printer_id, boundary) for (printer_id,) in affected)
        if not keys:
            continue
        selected = sorted(keys)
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
            SELECT source.printer_id, buckets.bucket, {_duck_aggregates()}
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
