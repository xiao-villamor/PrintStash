"""Bounded temperature series with explicit empty time buckets."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil

from app.core.config import settings
from app.core.time import ensure_utc
from app.modules.analytics.configuration import DuckDBConfig, configured_analytics
from app.modules.analytics.reads import (
    AnalyticsUnavailableReason,
    MonthlyAnalyticsUnavailable,
)
from app.modules.analytics.rollups import (
    Resolution,
    clickhouse_rollup_query,
    duck_rollups_exist,
)

_MAX_POINTS = 720
_SAMPLE_SECONDS = 5
_TEMPERATURES = ("nozzle_c", "bed_c", "chamber_c")
_BANDS = ", ".join(
    f"{column}_{fn}" for column in _TEMPERATURES for fn in ("min", "max")
)
_RAW_BANDS = ", ".join(
    f"{column} AS {column}_{fn}" for column in _TEMPERATURES for fn in ("min", "max")
)
_MERGED_BANDS = ", ".join(
    f"{fn}({column}_{fn})" for column in _TEMPERATURES for fn in ("min", "max")
)


@dataclass(frozen=True)
class TemperaturePoint:
    at: datetime
    samples: int
    nozzle_min_c: float | None = None
    nozzle_max_c: float | None = None
    bed_min_c: float | None = None
    bed_max_c: float | None = None
    chamber_min_c: float | None = None
    chamber_max_c: float | None = None


@dataclass(frozen=True)
class TemperatureSeries:
    start_at: datetime
    end_at: datetime
    step_seconds: int
    points: list[TemperaturePoint]


@dataclass(frozen=True)
class SeriesWindow:
    start: datetime
    end: datetime
    anchor: datetime
    step: int
    resolution: Resolution | None

    @classmethod
    def for_range(cls, start: datetime, end: datetime) -> "SeriesWindow":
        minimum = ceil((end - start).total_seconds() / _MAX_POINTS)
        resolution = next(
            (level for level in reversed(Resolution) if minimum >= level), None
        )
        anchor = resolution.floor(start) if resolution else start
        quantum = int(resolution) if resolution else _SAMPLE_SECONDS
        step = ceil((end - anchor).total_seconds() / (_MAX_POINTS * quantum)) * quantum
        return cls(start, end, anchor, max(step, quantum), resolution)

    def complete_range(
        self, resolution: Resolution | None
    ) -> tuple[datetime, datetime]:
        if resolution is None:
            return self.start, self.start
        first = resolution.floor(self.start)
        if first < self.start:
            first += timedelta(seconds=resolution)
        return first, resolution.floor(self.end)

    def points(self, rows) -> list[TemperaturePoint]:
        buckets = {row[0]: row[1:] for row in rows}
        length = ceil((self.end - self.anchor).total_seconds() / self.step)
        return [
            TemperaturePoint(
                max(self.anchor + timedelta(seconds=index * self.step), self.start),
                *buckets.get(index, (0,)),
            )
            for index in range(length)
        ]


def read_temperature_series(
    printer_id: int, start_at: datetime, end_at: datetime
) -> TemperatureSeries | MonthlyAnalyticsUnavailable:
    config = configured_analytics()
    if config is None:
        reason = (
            AnalyticsUnavailableReason.DEPENDENCY_UNAVAILABLE
            if settings.analytics_url.get_secret_value()
            else AnalyticsUnavailableReason.DISABLED
        )
        return MonthlyAnalyticsUnavailable(reason=reason)
    start, end = ensure_utc(start_at), ensure_utc(end_at)
    window = SeriesWindow.for_range(start, end)
    rows = []
    if isinstance(config, DuckDBConfig):
        from app.modules.analytics.duckdb_projection import connect

        if not config.path.is_file():
            return MonthlyAnalyticsUnavailable(
                reason=AnalyticsUnavailableReason.REBUILDING
            )
        with connect(config.path) as engine:
            if engine.sql(
                "SELECT 1 FROM information_schema.tables WHERE table_name = 'printer_telemetry'"
            ).fetchone():
                rows = _duck_series(
                    engine,
                    printer_id,
                    window,
                )
    else:
        from app.modules.analytics.clickhouse_projection import QueryClass, connect

        with connect(config, read=QueryClass.SERIES) as client:
            if client.command("EXISTS TABLE printer_telemetry"):
                rows = _clickhouse_series(client, printer_id, window)
    return TemperatureSeries(start, end, window.step, window.points(rows))


def _duck_series(engine, printer_id: int, window: SeriesWindow):
    resolution = (
        window.resolution if window.resolution and duck_rollups_exist(engine) else None
    )
    complete_start, complete_end = window.complete_range(resolution)
    bindings: list[object] = []
    queries: list[str] = []
    if resolution is not None:
        queries.append(
            f"SELECT bucket AS reading_at, samples, {_BANDS} FROM {resolution.name_sql} "
            "WHERE printer_id = ? AND bucket >= ? AND bucket < ?"
        )
        bindings.extend(
            (
                printer_id,
                complete_start.replace(tzinfo=None),
                complete_end.replace(tzinfo=None),
            )
        )
    for start, end in ((window.start, complete_start), (complete_end, window.end)):
        if start < end:
            queries.append(
                f"SELECT sampled_at AS reading_at, 1 AS samples, {_RAW_BANDS} "
                "FROM printer_telemetry WHERE printer_id = ? AND sampled_at >= ? AND sampled_at < ? AND state != 'offline'"
            )
            bindings.extend(
                (printer_id, start.replace(tzinfo=None), end.replace(tzinfo=None))
            )
    return engine.execute(
        f"""
        WITH readings AS ({" UNION ALL ".join(queries)})
        SELECT floor(epoch(reading_at - ?::TIMESTAMP) / ?)::BIGINT AS bucket,
               sum(samples), {_MERGED_BANDS}
        FROM readings GROUP BY bucket
        """,
        [*bindings, window.anchor.replace(tzinfo=None), window.step],
    ).fetchall()


def _clickhouse_series(client, printer_id: int, window: SeriesWindow):
    resolution = window.resolution
    complete_start, complete_end = window.complete_range(resolution)
    queries: list[str] = []
    if resolution is not None:
        queries.append(
            f"SELECT toDateTime64(bucket, 6, 'UTC') AS reading_at, samples, {_BANDS} FROM ({clickhouse_rollup_query(resolution)})"
        )
    for lower, upper, start, end in (
        ("start", "complete_start", window.start, complete_start),
        ("complete_end", "end", complete_end, window.end),
    ):
        if start < end:
            queries.append(f"""
                SELECT sampled_at AS reading_at, 1 AS samples, {_RAW_BANDS}
                FROM printer_telemetry WHERE printer_id = %(printer_id)s
                  AND sampled_at >= toDateTime64(%({lower})s, 6, 'UTC')
                  AND sampled_at < toDateTime64(%({upper})s, 6, 'UTC') AND state != 'offline'
            """)
    clickhouse_bands = ", ".join(
        f"{fn}OrNull({column}_{fn})"
        for column in _TEMPERATURES
        for fn in ("min", "max")
    )
    return client.query(
        f"""
        WITH toDateTime64(%(anchor)s, 6, 'UTC') AS from_at, readings AS ({" UNION ALL ".join(queries)})
        SELECT intDiv(toUnixTimestamp64Micro(reading_at) - toUnixTimestamp64Micro(from_at), %(step)s * 1000000) AS bucket,
               sum(samples), {clickhouse_bands}
        FROM readings GROUP BY bucket HAVING sum(samples) > 0
        """,
        parameters={
            "printer_id": printer_id,
            "anchor": window.anchor.replace(tzinfo=None).isoformat(sep=" "),
            "start": window.start.replace(tzinfo=None).isoformat(sep=" "),
            "end": window.end.replace(tzinfo=None).isoformat(sep=" "),
            "complete_start": complete_start.replace(tzinfo=None).isoformat(sep=" "),
            "complete_end": complete_end.replace(tzinfo=None).isoformat(sep=" "),
            "step": window.step,
        },
    ).result_rows
