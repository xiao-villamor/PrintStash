"""Append-only telemetry sampled from a provider status snapshot."""

from collections.abc import Sequence
from dataclasses import astuple, dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from math import isfinite
from pathlib import Path
from re import search
from typing import TYPE_CHECKING

from printstash_core.printers.models import PrinterSnapshot

from app.core.time import ensure_utc
from app.modules.analytics.duckdb_telemetry import (
    ensure_duckdb_ledger,
    insert_duckdb_records,
    prune_duckdb_records,
)
from app.modules.analytics.layout import TELEMETRY_LEDGER, Dialect, physical_columns
from app.modules.analytics.rollups import (
    clickhouse_projection_ddl,
    ensure_clickhouse_rollups,
    refresh_duck_rollups,
)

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


_COLUMNS = tuple(column.name for column in TELEMETRY_LEDGER)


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


def append_duckdb(
    path: Path,
    samples: Sequence[TelemetrySample],
    retention_days: int | None,
    *,
    at: datetime | None = None,
) -> None:
    from app.modules.analytics.duckdb_projection import connect

    with connect(path) as analytics:
        analytics.begin()
        try:
            ensure_duckdb_ledger(analytics)
            _ensure_duckdb_retention(analytics)
            records = [duckdb_record(sample) for sample in samples]
            previous = analytics.sql(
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
            refresh_duck_rollups(
                analytics, [(row[0], row[1]) for row in records], cutoff
            )
            analytics.commit()
        except BaseException:
            analytics.rollback()
            raise


def ensure_clickhouse_ledger(
    client: Client, retention_days: int | None, *, table: str = "printer_telemetry"
) -> None:
    ttl = _clickhouse_ttl(retention_days) if retention_days is not None else ""
    client.command(f"""
        CREATE TABLE IF NOT EXISTS {table} (
            {physical_columns(TELEMETRY_LEDGER, Dialect.CLICKHOUSE)},
            {clickhouse_projection_ddl()}
        )
        ENGINE = MergeTree
        ORDER BY (printer_id, sampled_at)
        PARTITION BY toYYYYMMDD(sampled_at)
        {f"TTL {ttl}" if ttl else ""}
        SETTINGS deduplicate_merge_projection_mode = 'rebuild', ttl_only_drop_parts = 1, allow_nullable_key = 1
    """)


def _clickhouse_ttl(days: int) -> str:
    return f"toDateTime(sampled_at) + toIntervalDay({days}) DELETE"


def apply_clickhouse_retention(client: Client, retention_days: int | None) -> None:
    ddl = client.query("SHOW CREATE TABLE printer_telemetry").result_rows[0][0]
    match = search(r"TTL toDateTime\(sampled_at\) \+ toIntervalDay\((\d+)\)", ddl)
    if match is not None and retention_days is None:
        client.command("ALTER TABLE printer_telemetry REMOVE TTL")
    elif retention_days is not None and (
        match is None or int(match[1]) != retention_days
    ):
        client.command(
            f"ALTER TABLE printer_telemetry MODIFY TTL {_clickhouse_ttl(retention_days)} "
            "SETTINGS materialize_ttl_after_modify = 0"
        )


def append_clickhouse(
    client: Client, samples: Sequence[TelemetrySample], retention_days: int | None
) -> None:
    ensure_clickhouse_ledger(client, retention_days)
    ensure_clickhouse_rollups(client)
    apply_clickhouse_retention(client, retention_days)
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
