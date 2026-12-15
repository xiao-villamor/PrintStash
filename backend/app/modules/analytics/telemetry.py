"""Append-only telemetry sampled from a provider status snapshot."""

from collections.abc import Sequence
from dataclasses import astuple, dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from math import isfinite
from pathlib import Path
from typing import TYPE_CHECKING

from printstash_core.printers.models import PrinterSnapshot

from app.core.telemetry_sampling import TelemetryInterval
from app.core.time import ensure_utc
from app.modules.analytics.duckdb_telemetry import (
    _month_table,
    ensure_duckdb_ledger,
    has_telemetry_target,
    insert_duckdb_records,
    prune_duckdb_records,
)
from app.modules.analytics.rollups import refresh_duck_rollups

if TYPE_CHECKING:
    from duckdb import DuckDBPyConnection


class TelemetryPrinterState(StrEnum):
    PRINTING = "printing"
    IDLE = "idle"
    PAUSED = "paused"
    OFFLINE = "offline"


@dataclass(frozen=True)
class TelemetrySample:
    printer_id: int
    sampled_at: datetime
    state: TelemetryPrinterState
    print_job_id: int | None
    nozzle_c: float | None
    bed_c: float | None
    chamber_c: float | None
    progress: float | None
    fan: float | None
    speed: float | None
    nozzle_target_c: float | None = None
    bed_target_c: float | None = None


def _finite(value: float | None) -> float | None:
    return float(value) if value is not None and isfinite(value) else None


def from_snapshot(
    printer_id: int,
    sampled_at: datetime,
    snapshot: PrinterSnapshot | None,
    print_job_id: int | None,
) -> TelemetrySample:
    if snapshot is None:
        return TelemetrySample(
            printer_id,
            sampled_at,
            TelemetryPrinterState.OFFLINE,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
        )
    match snapshot.state:
        case "printing":
            state = TelemetryPrinterState.PRINTING
        case "paused":
            state = TelemetryPrinterState.PAUSED
        case _:
            state = TelemetryPrinterState.IDLE
    nozzle = snapshot.extruder
    bed = snapshot.bed
    chamber = snapshot.temperatures.get("chamber")
    return TelemetrySample(
        printer_id,
        sampled_at,
        state,
        print_job_id if state is not TelemetryPrinterState.IDLE else None,
        _finite(nozzle.temperature) if nozzle is not None else None,
        _finite(bed.temperature) if bed is not None else None,
        _finite(chamber.temperature) if chamber is not None else None,
        _finite(snapshot.progress),
        _finite(snapshot.fan_speed),
        _finite(snapshot.gcode_move.speed_factor),
        _finite(nozzle.target) if nozzle is not None else None,
        _finite(bed.target) if bed is not None else None,
    )


def duckdb_record(sample: TelemetrySample, interval: TelemetryInterval) -> tuple:
    printer_id, timestamp, *measurements = astuple(sample)
    return (
        printer_id,
        ensure_utc(timestamp).replace(tzinfo=None),
        *measurements,
        interval.seconds,
    )


def _ensure_duckdb_retention(analytics) -> None:
    analytics.execute("""
        CREATE TABLE IF NOT EXISTS printer_telemetry_retention (
            id BOOLEAN PRIMARY KEY CHECK (id),
            pruned_at TIMESTAMP NOT NULL,
            days INTEGER
        )
    """)
    analytics.execute(
        "ALTER TABLE printer_telemetry_retention ADD COLUMN IF NOT EXISTS days INTEGER"
    )


def recorded_printers(analytics: DuckDBPyConnection, sampled_at: datetime) -> list[int]:
    """Look up one occurrence in its month, including pre-partitioned stores."""
    at = ensure_utc(sampled_at).replace(tzinfo=None)
    month = _month_table(at)
    table = analytics.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'main' AND table_type = 'BASE TABLE' "
        "AND table_name IN ('printer_telemetry', ?) "
        "ORDER BY table_name LIMIT 1",
        [month],
    ).fetchone()
    if table is None:
        return []
    rows = analytics.execute(
        f"SELECT printer_id FROM main.{table[0]} WHERE sampled_at = ? ORDER BY printer_id",
        [at],
    ).fetchall()
    return [printer_id for (printer_id,) in rows]


def first_recorded_at(analytics: DuckDBPyConnection) -> datetime | None:
    """Recover a missing vault marker from the committed ledger before pruning."""
    if not has_telemetry_target(analytics, "printer_telemetry", "sampled_at"):
        return None
    row = analytics.execute("SELECT min(sampled_at) FROM printer_telemetry").fetchone()
    assert row is not None
    return ensure_utc(row[0]) if row[0] is not None else None


def append_duckdb(
    path: Path,
    samples: Sequence[TelemetrySample],
    retention_days: int | None,
    *,
    interval: TelemetryInterval,
    at: datetime | None = None,
) -> None:
    """Append one sampling pass, each sample covering ``interval``."""
    from app.modules.analytics.duckdb_projection import connect

    with connect(path) as analytics:
        append_samples(analytics, samples, retention_days, interval=interval, at=at)


def append_samples(
    analytics: DuckDBPyConnection,
    samples: Sequence[TelemetrySample],
    retention_days: int | None,
    *,
    interval: TelemetryInterval,
    at: datetime | None,
) -> list[int]:
    """Commit this pass and return the printers whose readings survived retention."""
    analytics.begin()
    try:
        ensure_duckdb_ledger(analytics)
        _ensure_duckdb_retention(analytics)
        records = [duckdb_record(sample, interval) for sample in samples]
        previous = analytics.execute(
            "SELECT pruned_at, days FROM printer_telemetry_retention"
        ).fetchone()
        observed = [row[1] for row in records]
        if at is not None:
            observed.append(ensure_utc(at).replace(tzinfo=None))
        cutoff = None
        if observed:
            sampled_at = max(observed)
            if previous is not None:
                sampled_at = max(sampled_at, previous[0])
            if retention_days is not None:
                cutoff = sampled_at - timedelta(days=retention_days)
                records = [row for row in records if row[1] >= cutoff]
            due = (
                previous is None
                or previous[1] != retention_days
                or (
                    retention_days is not None
                    and previous[0] < sampled_at - timedelta(hours=1)
                )
            )
            if due:
                if cutoff is not None:
                    prune_duckdb_records(analytics, cutoff)
                analytics.execute(
                    "INSERT INTO printer_telemetry_retention VALUES (true, ?, ?) "
                    "ON CONFLICT (id) DO UPDATE SET pruned_at = excluded.pruned_at, days = excluded.days",
                    [sampled_at, retention_days],
                )
            else:
                cutoff = None
        if records:
            insert_duckdb_records(analytics, records)
        refresh_duck_rollups(analytics, [(row[0], row[1]) for row in records], cutoff)
        analytics.commit()
    except BaseException:
        analytics.rollback()
        raise
    return [row[0] for row in records]
