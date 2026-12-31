"""Reconstruct printer state intervals from the committed DuckDB ledger."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from app.core.telemetry_sampling import LONGEST_SAMPLE_SECONDS
from app.core.time import ensure_utc
from app.modules.analytics.duckdb_state_rollups import (
    STATE_ROLLUP_TABLE,
    has_state_rollups,
)
from app.modules.analytics.duckdb_telemetry import sample_seconds
from app.modules.analytics.layout import ID_LIST, id_list
from app.modules.analytics.telemetry import TelemetryPrinterState

if TYPE_CHECKING:
    from duckdb import DuckDBPyConnection


@dataclass(frozen=True)
class StateIntervalRange:
    start_at: datetime
    end_at: datetime

    def __post_init__(self) -> None:
        if self.start_at.utcoffset() is None or self.end_at.utcoffset() is None:
            raise ValueError("Printer state bounds must include a timezone")
        if self.start_at.astimezone(UTC) >= self.end_at.astimezone(UTC):
            raise ValueError("Printer state start must precede its end")


@dataclass(frozen=True)
class PrinterStateInterval:
    """One maximal [starts_at, ends_at) span, keyed by printer and start.

    Endpoints are UTC. A null state denotes unobserved time, including time
    beyond retention. Offline is a state the sampler actually recorded.
    """

    printer_id: int
    starts_at: datetime
    ends_at: datetime
    state: TelemetryPrinterState | None


@dataclass(frozen=True)
class PrinterUtilization:
    printer_id: int
    observed_intervals: int
    available_intervals: int
    offline_intervals: int
    maintenance_intervals: int
    unknown_intervals: int
    printing_us: int
    available_us: int
    offline_us: int
    maintenance_us: int
    unknown_us: int


# Existing vaults keep serving the same intervals until their next telemetry
# write builds the derived table. Include a possible preceding observation.
# Each sample covers its own interval; the lookback reaches a sample taken at
# the longest interval before the range that still covers its start.
_RAW_SPANS = """
    SELECT t.printer_id, t.sampled_at AS starts_at,
           least(t.sampled_at + to_seconds({seconds}), lead(t.sampled_at) OVER w) AS ends_at,
           t.state
    FROM printer_telemetry t
    JOIN requested p USING (printer_id)
    WHERE sampled_at > $start_at::TIMESTAMP - $lookback::INTERVAL
      AND sampled_at < $end_at::TIMESTAMP
    WINDOW w AS (PARTITION BY t.printer_id ORDER BY sampled_at)
"""
_ROLLED_SPANS = f"""
    SELECT printer_id, starts_at, ends_at, state
    FROM {STATE_ROLLUP_TABLE} JOIN requested USING (printer_id)
    WHERE bucket >= date_trunc('hour', $start_at::TIMESTAMP) AND bucket < $end_at::TIMESTAMP
      AND starts_at < $end_at::TIMESTAMP AND ends_at > $start_at::TIMESTAMP
"""
_EMPTY_SPANS = """
    SELECT printer_id, NULL::TIMESTAMP AS starts_at, NULL::TIMESTAMP AS ends_at, NULL::VARCHAR AS state
    FROM requested WHERE FALSE
"""
_INTERVALS = """
    WITH requested AS (
        SELECT unnest($printer_ids::BIGINT[]) AS printer_id
    ), observed AS ({observed}), clipped AS (
        SELECT printer_id, greatest(starts_at, $start_at::TIMESTAMP) AS starts_at,
               least(ends_at, $end_at::TIMESTAMP) AS ends_at, state
        FROM observed
    ), samples AS (
        SELECT * FROM clipped WHERE ends_at > starts_at
    ), spans AS (
        SELECT * FROM samples
        UNION ALL
        SELECT printer_id, lag(ends_at, 1, $start_at::TIMESTAMP) OVER w, starts_at, NULL
        FROM samples
        WINDOW w AS (PARTITION BY printer_id ORDER BY starts_at)
        UNION ALL
        SELECT p.printer_id, coalesce(max(s.ends_at), $start_at::TIMESTAMP),
               $end_at::TIMESTAMP, NULL
        FROM requested p LEFT JOIN samples s USING (printer_id)
        GROUP BY p.printer_id
    ), edges AS (
        SELECT *, lag(ends_at) OVER w IS DISTINCT FROM starts_at
               OR lag(state) OVER w IS DISTINCT FROM state AS new_span
        FROM spans WHERE ends_at > starts_at
        WINDOW w AS (PARTITION BY printer_id ORDER BY starts_at)
    ), islands AS (
        SELECT *, sum(new_span::INTEGER) OVER (
            PARTITION BY printer_id ORDER BY starts_at ROWS UNBOUNDED PRECEDING
        ) AS span
        FROM edges
    ), printer_state_interval AS (
        SELECT printer_id, min(starts_at) AS starts_at, max(ends_at) AS ends_at, state
        FROM islands GROUP BY printer_id, span, state
    )
"""

# The greatest preceding end keeps nested windows in the same overlap group.
# Measure the union's intersection with observed online time.
_MAINTENANCE = """
    , maintenance AS (
        SELECT m.printer_id, greatest(m.starts_at, $start_at::TIMESTAMP) AS starts_at,
               least(m.ends_at, $end_at::TIMESTAMP) AS ends_at
        FROM analytics_maintenance_window m
        JOIN requested p USING (printer_id)
        WHERE m.present AND m.starts_at < $end_at::TIMESTAMP
            AND m.ends_at > $start_at::TIMESTAMP AND m.ends_at > m.starts_at
    ), maintenance_edges AS (
        SELECT *, starts_at > coalesce(max(ends_at) OVER (
            PARTITION BY printer_id ORDER BY starts_at, ends_at
            ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
        ), '-infinity'::TIMESTAMP) AS new_span
        FROM maintenance
    ), maintenance_islands AS (
        SELECT *, sum(new_span::INTEGER) OVER (
            PARTITION BY printer_id ORDER BY starts_at, ends_at
        ) AS span
        FROM maintenance_edges
    ), merged_maintenance AS (
        SELECT printer_id, min(starts_at) AS starts_at, max(ends_at) AS ends_at
        FROM maintenance_islands GROUP BY printer_id, span
    )
"""

_UTILIZATION = (
    _MAINTENANCE
    + """
    , interval_durations AS (
        SELECT s.printer_id, s.state, s.starts_at,
               epoch_us(s.ends_at) - epoch_us(s.starts_at) AS duration,
               coalesce(sum(epoch_us(least(s.ends_at, m.ends_at))
                  - epoch_us(greatest(s.starts_at, m.starts_at)))
                  FILTER (WHERE m.starts_at IS NOT NULL), 0) AS maintenance
        FROM printer_state_interval s
        LEFT JOIN merged_maintenance m ON s.printer_id = m.printer_id
          AND s.state != 'offline'
          AND m.starts_at < s.ends_at AND m.ends_at > s.starts_at
        GROUP BY s.printer_id, s.state, s.starts_at, s.ends_at
    ), coverage AS (
        SELECT *, CASE WHEN state != 'offline' THEN duration - maintenance ELSE 0 END AS available
        FROM interval_durations
    )
    SELECT printer_id, count(state), count(*) FILTER (WHERE available > 0),
           count(*) FILTER (WHERE state = 'offline'),
           count(*) FILTER (WHERE maintenance > 0), count(*) FILTER (WHERE state IS NULL),
           coalesce(sum(available) FILTER (WHERE state = 'printing'), 0),
           sum(available),
           coalesce(sum(duration) FILTER (WHERE state = 'offline'), 0),
           sum(maintenance),
           coalesce(sum(duration) FILTER (WHERE state IS NULL), 0)
    FROM coverage GROUP BY printer_id ORDER BY printer_id
"""
)


_FLEET_UTILIZATION = (
    _MAINTENANCE
    + """
    , buckets AS (
        SELECT unnest($starts::TIMESTAMP[]) AS bucket, unnest($ends::TIMESTAMP[]) AS bucket_end
    ), clipped_buckets AS (
        SELECT s.printer_id, b.bucket, s.state,
               greatest(s.starts_at, b.bucket) AS starts_at,
               least(s.ends_at, b.bucket_end) AS ends_at
        FROM printer_state_interval s
        JOIN buckets b ON s.starts_at < b.bucket_end AND s.ends_at > b.bucket
        WHERE s.state IN ('printing', 'idle', 'paused')
    ), available AS (
        SELECT s.printer_id, s.bucket, s.state, s.starts_at,
               epoch_us(s.ends_at) - epoch_us(s.starts_at) -
               coalesce(sum(epoch_us(least(s.ends_at, m.ends_at)) -
                   epoch_us(greatest(s.starts_at, m.starts_at))) FILTER (WHERE m.starts_at IS NOT NULL), 0)
                   AS duration
        FROM clipped_buckets s LEFT JOIN merged_maintenance m
            ON s.printer_id = m.printer_id AND m.starts_at < s.ends_at AND m.ends_at > s.starts_at
        GROUP BY s.printer_id, s.bucket, s.state, s.starts_at, s.ends_at
    )
    SELECT printer_id, bucket, coalesce(sum(duration) FILTER (WHERE state = 'printing'), 0),
           sum(duration)
    FROM available GROUP BY printer_id, bucket ORDER BY printer_id, bucket
"""
)


def _has_ledger(engine: "DuckDBPyConnection") -> bool:
    return (
        engine.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = 'main' AND table_name = 'printer_telemetry'"
        ).fetchone()
        is not None
    )


def first_observation(
    engine: "DuckDBPyConnection", printer_ids: tuple[int, ...]
) -> datetime | None:
    """When the retained telemetry of these printers begins, if any was kept."""
    if has_state_rollups(engine):
        column, table = "starts_at", STATE_ROLLUP_TABLE
    elif _has_ledger(engine):
        column, table = "sampled_at", "printer_telemetry"
    else:
        return None
    [(first,)] = engine.execute(
        f"SELECT min({column}) FROM {table} "
        f"WHERE printer_id IN (SELECT unnest({ID_LIST}))",
        [id_list(printer_ids)],
    ).fetchall()
    return None if first is None else ensure_utc(first)


def _read_intervals(
    engine: "DuckDBPyConnection",
    printer_ids: tuple[int, ...],
    period: StateIntervalRange,
    select: str,
    bucket_bounds: dict | None = None,
) -> list[tuple]:
    if not printer_ids:
        return []
    bindings = {
        "printer_ids": printer_ids,
        "start_at": period.start_at.astimezone(UTC).replace(tzinfo=None),
        "end_at": period.end_at.astimezone(UTC).replace(tzinfo=None),
        **(bucket_bounds if bucket_bounds is not None else {}),
    }
    if has_state_rollups(engine):
        observed = _ROLLED_SPANS
    elif _has_ledger(engine):
        observed = _RAW_SPANS.format(seconds=sample_seconds(engine, "t."))
        bindings["lookback"] = timedelta(seconds=LONGEST_SAMPLE_SECONDS)
    else:
        observed = _EMPTY_SPANS
    return engine.execute(
        _INTERVALS.format(observed=observed) + select, bindings
    ).fetchall()


def read_printer_state_intervals(
    engine: "DuckDBPyConnection", printer_id: int, period: StateIntervalRange
) -> list[PrinterStateInterval]:
    """Read the whole bounded period for an already authorized printer."""
    return read_fleet_state_intervals(engine, (printer_id,), period)


def read_fleet_state_intervals(
    engine: "DuckDBPyConnection",
    printer_ids: tuple[int, ...],
    period: StateIntervalRange,
) -> list[PrinterStateInterval]:
    rows = _read_intervals(
        engine,
        printer_ids,
        period,
        " SELECT printer_id, starts_at, ends_at, state "
        "FROM printer_state_interval ORDER BY printer_id, starts_at",
    )
    return [
        PrinterStateInterval(
            id_,
            ensure_utc(start),
            ensure_utc(end),
            TelemetryPrinterState(state) if state is not None else None,
        )
        for id_, start, end, state in rows
    ]


def read_utilization(
    engine: "DuckDBPyConnection",
    printer_ids: tuple[int, ...],
    period: StateIntervalRange,
) -> list[PrinterUtilization]:
    return [
        PrinterUtilization(*row)
        for row in _read_intervals(engine, printer_ids, period, _UTILIZATION)
    ]


def read_bucketed_utilization(
    engine: "DuckDBPyConnection",
    printer_ids: tuple[int, ...],
    buckets: tuple[tuple[datetime, datetime], ...],
) -> dict[tuple[int, datetime], tuple[int, int]]:
    return {
        (printer_id, ensure_utc(bucket)): (printing, available)
        for printer_id, bucket, printing, available in _read_intervals(
            engine,
            printer_ids,
            StateIntervalRange(buckets[0][0], buckets[-1][1]),
            _FLEET_UTILIZATION,
            {
                "starts": [start.replace(tzinfo=None) for start, _ in buckets],
                "ends": [end.replace(tzinfo=None) for _, end in buckets],
            },
        )
    }
