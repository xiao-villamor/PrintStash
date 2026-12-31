"""Read columnar telemetry series from a single DuckDB snapshot."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, Field

from app.core.telemetry_sampling import TelemetryInterval
from app.core.time import ensure_utc
from app.modules.analytics.configuration import (
    AnalyticsUnavailableReason,
    analytics_configuration,
)
from app.modules.analytics.duckdb_state_intervals import (
    PrinterStateInterval,
    StateIntervalRange,
    read_printer_state_intervals,
)
from app.modules.analytics.duckdb_telemetry import has_telemetry_target
from app.modules.analytics.layout import SAMPLE_SECONDS, TELEMETRY_TARGET_COLUMNS
from app.modules.analytics.reads import MonthlyAnalyticsUnavailable
from app.modules.analytics.rollups import (
    PUBLIC_RESOLUTIONS,
    Resolution,
    duck_rollup_levels,
)
from app.modules.analytics.series_scope import PrintSeriesContext
from app.modules.analytics.series_window import (
    SeriesBucket,
    SeriesStep,
    SeriesWindow,
    SeriesWindowError,
)
from app.modules.analytics.telemetry import TelemetryPrinterState

if TYPE_CHECKING:
    from duckdb import DuckDBPyConnection


class SeriesName(StrEnum):
    NOZZLE = "nozzle"
    BED = "bed"
    CHAMBER = "chamber"
    NOZZLE_TARGET = "nozzle_target"
    BED_TARGET = "bed_target"
    FAN = "fan"
    SPEED = "speed"
    PROGRESS = "progress"

    @property
    def column(self) -> str:
        return {
            self.NOZZLE: "nozzle_c",
            self.BED: "bed_c",
            self.CHAMBER: "chamber_c",
            self.NOZZLE_TARGET: "nozzle_target_c",
            self.BED_TARGET: "bed_target_c",
            self.FAN: "fan",
            self.SPEED: "speed",
            self.PROGRESS: "progress",
        }[self]

    @property
    def kind(self) -> "SeriesKind":
        if self in (self.NOZZLE_TARGET, self.BED_TARGET):
            return SeriesKind.SETPOINT
        if self in (self.FAN, self.SPEED, self.PROGRESS):
            return SeriesKind.LAST
        return SeriesKind.GAUGE


class SeriesKind(StrEnum):
    GAUGE = "gauge"
    LAST = "last"
    SETPOINT = "setpoint"


class SeriesUnit(StrEnum):
    CELSIUS = "celsius"
    PERCENT = "percent"


class SeriesTier(StrEnum):
    RAW = "raw"
    MINUTE = "1m"
    HOUR = "1h"


class GapReason(StrEnum):
    OFFLINE = "offline"
    NO_DATA = "no_data"
    RETENTION = "retention"


class GaugeSeries(BaseModel):
    kind: Literal[SeriesKind.GAUGE] = SeriesKind.GAUGE
    unit: Literal[SeriesUnit.CELSIUS] = SeriesUnit.CELSIUS
    avg: list[float | None]
    min: list[float | None]
    max: list[float | None]
    n: list[int]


class LastSeries(BaseModel):
    kind: Literal[SeriesKind.LAST] = SeriesKind.LAST
    unit: Literal[SeriesUnit.PERCENT] = SeriesUnit.PERCENT
    last: list[float | None]
    n: list[int]


class SetpointSeries(BaseModel):
    kind: Literal[SeriesKind.SETPOINT] = SeriesKind.SETPOINT
    unit: Literal[SeriesUnit.CELSIUS] = SeriesUnit.CELSIUS
    last: list[float | None]
    n: list[int]


@dataclass(frozen=True)
class Coverage:
    received: int
    expected: int


class Gap(BaseModel):
    starts_at: datetime = Field(serialization_alias="from")
    ends_at: datetime = Field(serialization_alias="to")
    reason: GapReason


class TelemetrySeries(BaseModel):
    step: SeriesStep
    tier: SeriesTier
    starts_at: datetime = Field(serialization_alias="from")
    ends_at: datetime = Field(serialization_alias="to")
    tz: str
    t: list[datetime]
    coverage: list[Coverage]
    series: dict[
        SeriesName,
        Annotated[
            GaugeSeries | LastSeries | SetpointSeries, Field(discriminator="kind")
        ],
    ]
    partial_last: bool
    gaps: list[Gap]
    state: list[PrinterStateInterval]
    retention_from: datetime | None
    as_of: datetime
    job: PrintSeriesContext | None


def parse_series_names(value: str) -> tuple[SeriesName, ...]:
    try:
        names = tuple(SeriesName(name) for name in value.split(","))
    except ValueError:
        raise SeriesWindowError("Unknown telemetry series") from None
    if len(set(names)) != len(names):
        raise SeriesWindowError("Duplicate telemetry series")
    return names


def read_series(
    printer_id: int,
    names: tuple[SeriesName, ...],
    start: datetime,
    end: datetime,
    timezone: str,
    step: SeriesStep | None,
    since: datetime | None = None,
    since_step: SeriesStep | None = None,
    job: PrintSeriesContext | None = None,
    *,
    interval: TelemetryInterval,
) -> TelemetrySeries | MonthlyAnalyticsUnavailable:
    as_of = datetime.now(UTC)
    window = SeriesWindow.plan(
        start, end, timezone, step, shortest=timedelta(seconds=interval.seconds)
    )
    if since is None or (since_step is not None and since_step is not window.step):
        buckets = window.buckets
    else:
        if since.utcoffset() is None:
            raise SeriesWindowError("Series cursor must include a timezone")
        try:
            cursor = since.astimezone(UTC)
        except OverflowError:
            raise SeriesWindowError(
                "Series cursor is outside the supported calendar"
            ) from None
        buckets = tuple(bucket for bucket in window.buckets if bucket.at > cursor)
    config = analytics_configuration()
    if isinstance(config, AnalyticsUnavailableReason):
        return MonthlyAnalyticsUnavailable(reason=config)
    if not config.path.is_file():
        return MonthlyAnalyticsUnavailable(reason=AnalyticsUnavailableReason.REBUILDING)

    from app.modules.analytics.duckdb_projection import connect

    with connect(config.path) as engine:
        engine.begin()
        tables = {
            row[0]
            for row in engine.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main' "
                "AND table_name IN ('printer_telemetry', 'printer_telemetry_retention')"
            ).fetchall()
        }
        levels = duck_rollup_levels(engine)
        tier = (
            window.tier
            if all(level in levels for level in PUBLIC_RESOLUTIONS)
            else None
        )
        rows = (
            _read_buckets(
                engine, printer_id, buckets, levels if tier is not None else (), names
            )
            if buckets and "printer_telemetry" in tables
            else {}
        )
        intervals = (
            read_printer_state_intervals(
                engine,
                printer_id,
                StateIntervalRange(buckets[0].starts_at, buckets[-1].ends_at),
            )
            if buckets
            else []
        )
        retention_from = (
            _retention_from(engine) if "printer_telemetry_retention" in tables else None
        )
        engine.commit()

    return TelemetrySeries(
        step=window.step,
        tier={
            None: SeriesTier.RAW,
            Resolution.MINUTE: SeriesTier.MINUTE,
            Resolution.HOUR: SeriesTier.HOUR,
        }[tier],
        starts_at=window.buckets[0].starts_at,
        ends_at=window.buckets[-1].ends_at,
        tz=timezone,
        t=[bucket.at for bucket in buckets],
        coverage=_coverage(buckets, intervals),
        series={
            name: _columns(name, _series_values(rows, len(buckets), index))
            for index, name in enumerate(names)
        },
        partial_last=min(window.buckets[-1].ends_at, as_of)
        < window.buckets[-1].boundary,
        gaps=list(_gaps(intervals, retention_from)),
        state=intervals,
        retention_from=retention_from,
        as_of=as_of,
        job=job,
    )


def _coverage_slots(duration: timedelta) -> int:
    slots, remainder = divmod(duration, timedelta(seconds=SAMPLE_SECONDS))
    return slots + bool(remainder)


def _coverage(
    buckets: Sequence[SeriesBucket], intervals: Sequence[PrinterStateInterval]
) -> list[Coverage]:
    """Intersect the two ordered timelines once, including carry-in at zoom edges.

    A sample can cover several buckets, or be cut short by a newer state.
    Only sensor values belong exclusively to the bucket of the reading.
    """
    result = []
    timeline = iter(intervals)
    current = next(timeline, None)
    for bucket in buckets:
        online = timedelta()
        while current is not None and current.starts_at < bucket.ends_at:
            if current.state not in (None, TelemetryPrinterState.OFFLINE):
                online += min(current.ends_at, bucket.ends_at) - max(
                    current.starts_at, bucket.starts_at
                )
            if current.ends_at > bucket.ends_at:
                break
            current = next(timeline, None)
        result.append(
            Coverage(
                _coverage_slots(online),
                _coverage_slots(bucket.ends_at - bucket.starts_at),
            )
        )
    return result


def _retention_from(engine: "DuckDBPyConnection") -> datetime | None:
    row = engine.execute(
        "SELECT pruned_at, days FROM printer_telemetry_retention"
    ).fetchone()
    if row is None or row[1] is None:
        return None
    return ensure_utc(row[0]) - timedelta(days=row[1])


def _gaps(intervals: Sequence[PrinterStateInterval], retention_from: datetime | None):
    for interval in intervals:
        start, end = interval.starts_at, interval.ends_at
        if interval.state is TelemetryPrinterState.OFFLINE:
            yield Gap(starts_at=start, ends_at=end, reason=GapReason.OFFLINE)
        elif interval.state is None:
            if retention_from is not None and start < retention_from:
                yield Gap(
                    starts_at=start,
                    ends_at=min(end, retention_from),
                    reason=GapReason.RETENTION,
                )
                start = retention_from
            if start < end:
                yield Gap(starts_at=start, ends_at=end, reason=GapReason.NO_DATA)


def _read_buckets(
    engine: "DuckDBPyConnection",
    printer_id: int,
    buckets: tuple[SeriesBucket, ...],
    levels: tuple[Resolution, ...],
    names: tuple[SeriesName, ...],
) -> dict[int, tuple]:
    # Only complete persisted buckets can join a requested bucket. Read raw
    # samples only where even a complete minute cannot fit.
    raw: list[tuple[int, datetime, datetime]] = []
    rolled: dict[Resolution, list[tuple[int, datetime, datetime]]] = {
        level: [] for level in levels
    }
    for index, bucket in enumerate(buckets):
        remaining = [(bucket.starts_at, bucket.ends_at)]
        for level, windows in rolled.items():
            edges = []
            for start, end in remaining:
                first, last = level.floor(start), level.floor(end)
                if first < start:
                    first += timedelta(seconds=level)
                if first >= last:
                    edges.append((start, end))
                    continue
                windows.append((index, first, last))
                if start < first:
                    edges.append((start, first))
                if last < end:
                    edges.append((last, end))
            remaining = edges
        raw.extend((index, start, end) for start, end in remaining)

    columns = [name.column for name in names]
    queries = []
    bindings: list[object] = []
    needs_targets = any(column in TELEMETRY_TARGET_COLUMNS for column in columns)
    if raw:
        raw_columns = columns
        if needs_targets and not has_telemetry_target(engine, "printer_telemetry"):
            raw_columns = [
                "NULL::DOUBLE" if column in TELEMETRY_TARGET_COLUMNS else column
                for column in columns
            ]
        fields = ", ".join(
            f"{column}::DOUBLE, ({column} IS NOT NULL)::BIGINT, {column}, {column}, {column}"
            for column in raw_columns
        )
        queries.append(_source(None, fields))
        bindings.extend(_bindings(raw, printer_id))
    for level, windows in rolled.items():
        if not windows:
            continue
        has_targets = not needs_targets or has_telemetry_target(
            engine, level.name_sql, "nozzle_target_c_last"
        )
        fields = ", ".join(
            ("0::BIGINT" if field == "count" else "NULL::DOUBLE")
            if not has_targets and column in TELEMETRY_TARGET_COLUMNS
            else f"{column}_{field}"
            for column in columns
            for field in ("sum", "count", "min", "max", "last")
        )
        queries.append(_source(level, fields))
        bindings.extend(_bindings(windows, printer_id))

    aliases = ", ".join(
        f"{column}_{field}"
        for column in columns
        for field in ("sum", "count", "min", "max", "last")
    )
    aggregates = ", ".join(
        f"sum({column}_sum) / nullif(sum({column}_count), 0), "
        f"min({column}_min), max({column}_max), arg_max({column}_last, reading_at), sum({column}_count)"
        for column in columns
    )
    return {
        index: tuple(values)
        for index, *values in engine.execute(
            f"""
            WITH readings(b, reading_at, {aliases}) AS ({" UNION ALL ".join(queries)})
            SELECT b, {aggregates}
            FROM readings GROUP BY b
            """,
            bindings,
        ).fetchall()
    }


def _source(level: Resolution | None, fields: str) -> str:
    windows = """
        SELECT bounds.b, bounds.lo, bounds.hi
        FROM unnest(from_json_strict(?, '[{"b":"INTEGER","lo":"TIMESTAMP","hi":"TIMESTAMP"}]')) AS windows(bounds)
    """
    if level is None:
        return f"""
            SELECT windows.b, source.sampled_at, {fields}
            FROM printer_telemetry AS source JOIN ({windows}) AS windows
              ON source.sampled_at >= windows.lo AND source.sampled_at < windows.hi
            WHERE printer_id = ? AND source.sampled_at >= ? AND source.sampled_at < ? AND state != 'offline'
        """
    # Expand only the requested rollup keys so the join uses equality even for
    # disjoint minute windows around civil time boundaries.
    return f"""
        SELECT windows.b, source.bucket, {fields}
        FROM {level.name_sql} AS source JOIN (
            SELECT b, unnest(range(lo, hi, INTERVAL {int(level)} SECOND)) AS bucket
            FROM ({windows})
        ) AS windows ON source.bucket = windows.bucket
        WHERE printer_id = ? AND source.bucket >= ? AND source.bucket < ?
    """


def _bindings(
    windows: list[tuple[int, datetime, datetime]], printer_id: int
) -> list[object]:
    # Bind one typed payload per source so DuckDB can decode the windows in
    # bulk. Binding three Python arrays dominates the work for small rollups.
    bounds = [
        {
            "b": index,
            "lo": start.replace(tzinfo=None).isoformat(),
            "hi": end.replace(tzinfo=None).isoformat(),
        }
        for index, start, end in windows
    ]
    return [
        json.dumps(bounds, separators=(",", ":")),
        printer_id,
        windows[0][1].replace(tzinfo=None),
        windows[-1][2].replace(tzinfo=None),
    ]


def _series_values(rows: dict[int, tuple], count: int, index: int) -> list[tuple]:
    start = index * 5
    return [
        rows[bucket][start : start + 5]
        if bucket in rows
        else (None, None, None, None, 0)
        for bucket in range(count)
    ]


def _columns(
    name: SeriesName, values: list[tuple]
) -> GaugeSeries | LastSeries | SetpointSeries:
    avg = [row[0] for row in values]
    lo = [row[1] for row in values]
    hi = [row[2] for row in values]
    last = [row[3] for row in values]
    n = [row[4] for row in values]
    if name.kind is SeriesKind.GAUGE:
        return GaugeSeries(avg=avg, min=lo, max=hi, n=n)
    if name.kind is SeriesKind.SETPOINT:
        return SetpointSeries(last=last, n=n)
    if name in (SeriesName.FAN, SeriesName.SPEED):
        last = [round(value * 100, 6) if value is not None else None for value in last]
    return LastSeries(last=last, n=n)
