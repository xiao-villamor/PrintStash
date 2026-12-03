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

_MAX_POINTS = 720
_SAMPLE_SECONDS = 5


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
    span = (end - start).total_seconds()
    step = max(
        _SAMPLE_SECONDS, ceil(span / (_MAX_POINTS * _SAMPLE_SECONDS)) * _SAMPLE_SECONDS
    )
    length = ceil(span / step)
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
                rows = engine.execute(
                    """
                    SELECT floor(epoch(sampled_at - ?::TIMESTAMP) / ?)::BIGINT AS bucket,
                           count(*), min(nozzle_c), max(nozzle_c), min(bed_c), max(bed_c),
                           min(chamber_c), max(chamber_c)
                    FROM printer_telemetry
                    WHERE printer_id = ? AND sampled_at >= ? AND sampled_at < ? AND state != 'offline'
                    GROUP BY bucket
                    """,
                    [
                        start.replace(tzinfo=None),
                        step,
                        printer_id,
                        start.replace(tzinfo=None),
                        end.replace(tzinfo=None),
                    ],
                ).fetchall()
    else:
        from app.modules.analytics.clickhouse_projection import connect

        with connect(config) as client:
            if client.command("EXISTS TABLE printer_telemetry"):
                rows = client.query(
                    """
                    WITH toDateTime64(%(start)s, 6, 'UTC') AS from_at
                    SELECT intDiv(toUnixTimestamp64Micro(sampled_at) - toUnixTimestamp64Micro(from_at), %(step)s * 1000000) AS bucket,
                           count(), min(nozzle_c), max(nozzle_c), min(bed_c), max(bed_c),
                           min(chamber_c), max(chamber_c)
                    FROM printer_telemetry
                    WHERE printer_id = %(printer_id)s
                      AND sampled_at >= from_at AND sampled_at < toDateTime64(%(end)s, 6, 'UTC')
                      AND state != 'offline'
                    GROUP BY bucket
                    """,
                    parameters={
                        "start": start.replace(tzinfo=None).isoformat(sep=" "),
                        "end": end.replace(tzinfo=None).isoformat(sep=" "),
                        "printer_id": printer_id,
                        "step": step,
                    },
                ).result_rows
    by_bucket = {row[0]: row[1:] for row in rows}
    return TemperatureSeries(
        start,
        end,
        step,
        [
            TemperaturePoint(start + timedelta(seconds=index * step), *by_bucket[index])
            if index in by_bucket
            else TemperaturePoint(start + timedelta(seconds=index * step), 0)
            for index in range(length)
        ],
    )
