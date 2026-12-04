"""UTC telemetry aggregates derived from the append-only raw ledger."""

from collections.abc import Sequence
from datetime import datetime
from enum import IntEnum

_COLUMNS = ("nozzle_c", "bed_c", "chamber_c", "progress", "fan", "speed")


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

    @property
    def clickhouse_bucket(self) -> str:
        return f"toStartOfInterval(sampled_at, INTERVAL 1 {self.name})"


def _duck_aggregates() -> str:
    fields = ["count(*) AS samples"]
    for column in _COLUMNS:
        for fn in ("sum", "count", "min", "max"):
            fields.append(f"{fn}({column}) AS {column}_{fn}")
        fields.append(f"arg_max({column}, sampled_at) AS {column}_last")
    return ", ".join(fields)


def _clickhouse_aggregates() -> str:
    online = "state != 'offline'"
    fields = [f"countIf({online}) AS samples"]
    for column in _COLUMNS:
        fields.extend(
            (
                f"sumOrNullIf({column}, {online}) AS {column}_sum",
                f"countIf({online} AND isNotNull({column})) AS {column}_count",
                f"minOrNullIf({column}, {online}) AS {column}_min",
                f"maxOrNullIf({column}, {online}) AS {column}_max",
                f"argMaxOrNullIf({column}, sampled_at, {online}) AS {column}_last",
            )
        )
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


def refresh_duck_rollups(
    engine, sampled: Sequence[tuple[int, datetime]], cutoff: datetime | None = None
) -> None:
    if not duck_rollups_exist(engine):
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


def _clickhouse_projections() -> dict[str, str]:
    return {
        **{level.name_sql: _clickhouse_rollup_select(level) for level in Resolution},
        "telemetry_by_job": (
            "SELECT printer_id, print_job_id, sampled_at, state, nozzle_c, bed_c, chamber_c "
            "ORDER BY print_job_id, sampled_at"
        ),
    }


def clickhouse_projection_ddl() -> str:
    return ",\n".join(
        f"PROJECTION {name} ({select})"
        for name, select in _clickhouse_projections().items()
    )


def _clickhouse_rollup_select(level: Resolution) -> str:
    return (
        f"SELECT printer_id, {level.clickhouse_bucket} AS bucket, {_clickhouse_aggregates()} "
        "GROUP BY printer_id, bucket"
    )


def ensure_clickhouse_rollups(client) -> None:
    installed = {
        row[0]
        for row in client.query(
            "SELECT name FROM system.projections WHERE database = currentDatabase() "
            "AND table = 'printer_telemetry'"
        ).result_rows
    }
    for name, select in _clickhouse_projections().items():
        if name not in installed:
            if name == "telemetry_by_job":
                client.command(
                    "ALTER TABLE printer_telemetry MODIFY SETTING allow_nullable_key = 1"
                )
            client.command(
                f"ALTER TABLE printer_telemetry ADD PROJECTION IF NOT EXISTS "
                f"{name} ({select})"
            )
            client.command(
                f"ALTER TABLE printer_telemetry MATERIALIZE PROJECTION {name}"
            )


def clickhouse_rollup_query(level: Resolution) -> str:
    return f"""
        SELECT printer_id, {level.clickhouse_bucket} AS bucket, {_clickhouse_aggregates()}
        FROM printer_telemetry
        WHERE printer_id = %(printer_id)s
          AND {level.clickhouse_bucket} >= toDateTime64(%(complete_start)s, 6, 'UTC')
          AND {level.clickhouse_bucket} < toDateTime64(%(complete_end)s, 6, 'UTC')
        GROUP BY printer_id, bucket
    """
