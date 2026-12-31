"""Maintain exact, rebuildable UTC-hour fragments of observed printer states."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from app.core.telemetry_sampling import LONGEST_SAMPLE_SECONDS
from app.modules.analytics.duckdb_telemetry import (
    duckdb_ledger_months,
    rollup_batches,
    sample_seconds,
)

if TYPE_CHECKING:
    from duckdb import DuckDBPyConnection

STATE_ROLLUP_TABLE = "telemetry_state_by_hour"
_HOUR = timedelta(hours=1)
# A sample covers its own interval. Reaching back the longest interval finds
# every earlier sample that can still carry into an hour.
_LOOKBACK = timedelta(seconds=LONGEST_SAMPLE_SECONDS)

# Each hour includes observations from before it when they can carry into it.
# Keep only state changes and the starts of coverage gaps before building
# spans. A gap is represented by the absence of a stored span.
_INSERT_SPANS = f"""
    INSERT INTO {STATE_ROLLUP_TABLE}
    WITH readings AS ({{readings}}), covered AS (
        SELECT *, sampled_at + to_seconds(seconds) AS expires_at FROM readings
    ), adjacent AS (
        SELECT *, lag(expires_at) OVER w AS previous_expires_at,
               lag(state) OVER w AS previous_state, lead(sampled_at) OVER w AS next_at
        FROM covered
        WINDOW w AS (PARTITION BY printer_id, bucket ORDER BY sampled_at)
    ), changes AS (
        SELECT *, previous_state IS DISTINCT FROM state
               OR previous_expires_at < sampled_at AS starts_state,
               next_at IS NULL OR next_at > expires_at AS starts_gap
        FROM adjacent WHERE starts_state OR starts_gap
    ), edges AS (
        SELECT printer_id, bucket, sampled_at AS edge_at, state FROM changes WHERE starts_state
        UNION ALL
        SELECT printer_id, bucket, expires_at, NULL FROM changes WHERE starts_gap
    ), clipped AS (
        SELECT printer_id, bucket, greatest(edge_at, bucket) AS starts_at,
               least(lead(edge_at) OVER w, bucket + INTERVAL 1 HOUR) AS ends_at, state
        FROM edges
        WINDOW w AS (PARTITION BY printer_id, bucket ORDER BY edge_at)
    )
    SELECT printer_id, bucket, starts_at, ends_at, state
    FROM clipped WHERE state IS NOT NULL AND starts_at < ends_at
    ORDER BY printer_id, bucket, starts_at
"""

_MONTH_READINGS = """
    SELECT printer_id, date_trunc('hour', sampled_at) AS bucket, sampled_at, state,
           {seconds} AS seconds
    FROM printer_telemetry
    WHERE sampled_at >= $month::TIMESTAMP AND sampled_at < $month::TIMESTAMP + INTERVAL 1 MONTH
    UNION ALL
    SELECT printer_id, date_trunc('hour', sampled_at + to_seconds({seconds})) AS bucket,
           sampled_at, state, {seconds} AS seconds
    FROM printer_telemetry
    WHERE sampled_at > $month::TIMESTAMP - $lookback::INTERVAL
      AND sampled_at < $month::TIMESTAMP + INTERVAL 1 MONTH
      AND bucket < $month::TIMESTAMP + INTERVAL 1 MONTH
      AND sampled_at < bucket AND sampled_at + to_seconds({seconds}) > bucket
"""

_KEYS = "SELECT unnest($printers::BIGINT[]) AS printer_id, unnest($buckets::TIMESTAMP[]) AS bucket"
_HOURLY_READINGS = f"""
    SELECT source.printer_id, hours.bucket, source.sampled_at, source.state,
           {{seconds}} AS seconds
    FROM printer_telemetry source JOIN ({_KEYS}) hours USING (printer_id)
    WHERE source.sampled_at > hours.bucket - $lookback::INTERVAL
      AND source.sampled_at < hours.bucket + INTERVAL 1 HOUR
      AND source.sampled_at > $first::TIMESTAMP - $lookback::INTERVAL
      AND source.sampled_at < $last::TIMESTAMP + INTERVAL 1 HOUR
"""


def has_state_rollups(engine: "DuckDBPyConnection") -> bool:
    return (
        engine.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = 'main' AND table_name = ?",
            [STATE_ROLLUP_TABLE],
        ).fetchone()
        is not None
    )


def rebuild_state_rollups(engine: "DuckDBPyConnection") -> None:
    engine.execute(f"""
        CREATE OR REPLACE TABLE {STATE_ROLLUP_TABLE} (
            printer_id BIGINT NOT NULL, bucket TIMESTAMP NOT NULL,
            starts_at TIMESTAMP NOT NULL, ends_at TIMESTAMP NOT NULL, state VARCHAR NOT NULL,
            PRIMARY KEY (printer_id, bucket, starts_at), CHECK (starts_at < ends_at)
        )
    """)
    # Also build a final carry hour in a month with no current partition.
    months = set(duckdb_ledger_months(engine))
    readings = _MONTH_READINGS.format(seconds=sample_seconds(engine))
    following = {(month + timedelta(days=32)).replace(day=1) for month in months}
    for month in sorted(months | following):
        engine.execute(
            _INSERT_SPANS.format(readings=readings),
            {"month": month, "lookback": _LOOKBACK},
        )


def refresh_state_rollups(
    engine: "DuckDBPyConnection",
    sampled: Sequence[tuple[int, datetime]],
    cutoff: datetime | None,
) -> None:
    if not has_state_rollups(engine):
        rebuild_state_rollups(engine)
        return

    keys: set[tuple[int, datetime]] = set()
    for printer_id, at in sampled:
        bucket = at.replace(minute=0, second=0, microsecond=0)
        keys.add((printer_id, bucket))
        following = bucket + _HOUR
        if at + _LOOKBACK > following:
            keys.add((printer_id, following))

    retained_through = None
    if cutoff is not None:
        boundary = cutoff.replace(minute=0, second=0, microsecond=0)
        # A reading removed in the boundary hour can have covered the next.
        retained_through = boundary + _HOUR
        engine.execute(f"DELETE FROM {STATE_ROLLUP_TABLE} WHERE bucket < ?", [boundary])
        keys.update(
            engine.execute(
                f"SELECT DISTINCT printer_id, bucket FROM {STATE_ROLLUP_TABLE} "
                "WHERE bucket IN (?, ?)",
                [boundary, retained_through],
            ).fetchall()
        )

    if not keys:
        return
    seconds = sample_seconds(engine, "source.")
    for batch in rollup_batches(keys, retained_through=retained_through):
        printers, buckets = zip(*batch, strict=True)
        bindings = {"printers": printers, "buckets": buckets}
        engine.execute(
            f"DELETE FROM {STATE_ROLLUP_TABLE} WHERE (printer_id, bucket) IN ({_KEYS})",
            bindings,
        )
        engine.execute(
            _INSERT_SPANS.format(readings=_HOURLY_READINGS.format(seconds=seconds)),
            {
                **bindings,
                "first": min(buckets),
                "last": max(buckets),
                "lookback": _LOOKBACK,
            },
        )
