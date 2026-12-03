"""Append-only telemetry sampled from a provider status snapshot."""

from collections.abc import Sequence
from dataclasses import astuple, dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from math import isfinite
from pathlib import Path
from typing import TYPE_CHECKING

from printstash_core.printers.models import PrinterSnapshot

from app.core.time import ensure_utc

if TYPE_CHECKING:
    from clickhouse_connect.driver.client import Client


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


_COLUMNS = (
    "printer_id",
    "sampled_at",
    "state",
    "print_job_id",
    "nozzle_c",
    "bed_c",
    "chamber_c",
    "progress",
    "fan",
    "speed",
)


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
    )


def duckdb_record(sample: TelemetrySample) -> tuple:
    printer_id, timestamp, *measurements = astuple(sample)
    return (printer_id, ensure_utc(timestamp).replace(tzinfo=None), *measurements)


def ensure_duckdb_ledger(analytics) -> None:
    analytics.execute("""
        CREATE TABLE IF NOT EXISTS printer_telemetry (
            printer_id BIGINT NOT NULL,
            sampled_at TIMESTAMP NOT NULL,
            state VARCHAR NOT NULL CHECK (state IN ('printing', 'idle', 'paused', 'offline')),
            print_job_id BIGINT,
            nozzle_c DOUBLE,
            bed_c DOUBLE,
            chamber_c DOUBLE,
            progress DOUBLE,
            fan DOUBLE,
            speed DOUBLE,
            PRIMARY KEY (printer_id, sampled_at)
        )
    """)
    analytics.execute("""
        CREATE TABLE IF NOT EXISTS printer_telemetry_retention (
            id BOOLEAN PRIMARY KEY CHECK (id),
            pruned_at TIMESTAMP NOT NULL
        )
    """)


def append_duckdb(
    path: Path, samples: Sequence[TelemetrySample], retention_days: int
) -> None:
    from app.modules.analytics.duckdb_projection import connect

    with connect(path) as analytics:
        analytics.begin()
        try:
            ensure_duckdb_ledger(analytics)
            if samples:
                analytics.executemany(
                    "INSERT INTO printer_telemetry VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                    [duckdb_record(sample) for sample in samples],
                )
                sampled_at = max(ensure_utc(sample.sampled_at) for sample in samples)
                previous = analytics.sql(
                    "SELECT pruned_at FROM printer_telemetry_retention"
                ).fetchone()
                if previous is None or ensure_utc(previous[0]) < ensure_utc(
                    sampled_at
                ) - timedelta(hours=1):
                    analytics.execute(
                        "DELETE FROM printer_telemetry WHERE sampled_at < ?",
                        [
                            (sampled_at - timedelta(days=retention_days)).replace(
                                tzinfo=None
                            )
                        ],
                    )
                    analytics.execute(
                        "INSERT INTO printer_telemetry_retention VALUES (true, ?) "
                        "ON CONFLICT (id) DO UPDATE SET pruned_at = excluded.pruned_at",
                        [sampled_at.replace(tzinfo=None)],
                    )
            analytics.commit()
        except BaseException:
            analytics.rollback()
            raise


def ensure_clickhouse_ledger(
    client: Client, retention_days: int, *, table: str = "printer_telemetry"
) -> None:
    client.command(f"""
        CREATE TABLE IF NOT EXISTS {table} (
            printer_id Int64,
            sampled_at DateTime64(6, 'UTC'),
            state Enum8('printing' = 1, 'idle' = 2, 'paused' = 3, 'offline' = 4),
            print_job_id Nullable(Int64),
            nozzle_c Nullable(Float64),
            bed_c Nullable(Float64),
            chamber_c Nullable(Float64),
            progress Nullable(Float64),
            fan Nullable(Float64),
            speed Nullable(Float64)
        )
        ENGINE = MergeTree
        ORDER BY (printer_id, sampled_at)
        PARTITION BY toYYYYMM(sampled_at)
        TTL toDateTime(sampled_at) + INTERVAL {retention_days} DAY DELETE
    """)


def append_clickhouse(
    client: Client, samples: Sequence[TelemetrySample], retention_days: int
) -> None:
    ensure_clickhouse_ledger(client, retention_days)
    if not samples:
        return
    sampled_at = ensure_utc(samples[0].sampled_at)
    prior = client.query(
        """
        SELECT printer_id FROM printer_telemetry
        WHERE printer_id IN %(ids)s AND sampled_at = toDateTime64(%(sampled_at)s, 6, 'UTC')
        """,
        parameters={
            "ids": tuple(sample.printer_id for sample in samples),
            "sampled_at": sampled_at.replace(tzinfo=None).isoformat(sep=" "),
        },
    ).result_rows
    captured = {row[0] for row in prior}
    rows = [astuple(sample) for sample in samples if sample.printer_id not in captured]
    if rows:
        client.insert("printer_telemetry", rows, column_names=_COLUMNS)
