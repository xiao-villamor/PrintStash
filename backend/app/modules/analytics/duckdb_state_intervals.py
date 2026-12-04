"""Reconstruct printer state intervals from the committed DuckDB ledger."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from app.core.time import ensure_utc
from app.modules.analytics.telemetry import SAMPLE_SECONDS, TelemetryPrinterState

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


# Restrict the ledger scan to the requested printers and time before sorting.
# Include one cadence before the lower bound to clip a preceding observation.
_READINGS = """
    SELECT t.printer_id, t.sampled_at, t.state FROM printer_telemetry t
    JOIN requested p USING (printer_id)
    WHERE sampled_at > $start_at::TIMESTAMP - $cadence::INTERVAL
      AND sampled_at < $end_at::TIMESTAMP
"""
_EMPTY_READINGS = """
    SELECT printer_id, NULL::TIMESTAMP AS sampled_at, NULL::VARCHAR AS state
    FROM requested WHERE FALSE
"""
_INTERVALS = """
    WITH requested AS (
        SELECT unnest($printer_ids::BIGINT[]) AS printer_id
    ), readings AS ({readings}), clipped AS (
        SELECT printer_id, greatest(sampled_at, $start_at::TIMESTAMP) AS starts_at,
               least(sampled_at + $cadence::INTERVAL, $end_at::TIMESTAMP,
                     lead(sampled_at) OVER w) AS ends_at, state
        FROM readings
        WINDOW w AS (PARTITION BY printer_id ORDER BY sampled_at)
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
_UTILIZATION = """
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
    ), interval_durations AS (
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


def _read_intervals(
    engine: "DuckDBPyConnection",
    printer_ids: tuple[int, ...],
    period: StateIntervalRange,
    select: str,
) -> list[tuple]:
    if not printer_ids:
        return []
    has_ledger = engine.execute(
        "SELECT 1 FROM information_schema.tables "
        "WHERE table_schema = 'main' AND table_name = 'printer_telemetry'"
    ).fetchone()
    return engine.execute(
        _INTERVALS.format(readings=_READINGS if has_ledger else _EMPTY_READINGS)
        + select,
        {
            "printer_ids": printer_ids,
            "start_at": period.start_at.astimezone(UTC).replace(tzinfo=None),
            "end_at": period.end_at.astimezone(UTC).replace(tzinfo=None),
            "cadence": timedelta(seconds=SAMPLE_SECONDS),
        },
    ).fetchall()


def read_printer_state_intervals(
    engine: "DuckDBPyConnection", printer_id: int, period: StateIntervalRange
) -> list[PrinterStateInterval]:
    """Read the whole bounded period for an already authorized printer."""
    rows = _read_intervals(
        engine,
        (printer_id,),
        period,
        " SELECT printer_id, starts_at, ends_at, state "
        "FROM printer_state_interval ORDER BY starts_at",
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
