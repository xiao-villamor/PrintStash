"""Append-only telemetry sampled from a provider status snapshot."""

from collections.abc import Sequence
from dataclasses import astuple, dataclass
from datetime import datetime
from enum import StrEnum
from math import isfinite
from pathlib import Path
from typing import TYPE_CHECKING

from printstash_core.printers.models import PrinterSnapshot

from app.core.telemetry_sampling import TelemetryInterval
from app.core.time import ensure_utc
from app.modules.analytics.duckdb_telemetry import append_ledger_records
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
    chamber = snapshot.chamber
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
        keys, cutoff = append_ledger_records(
            analytics,
            (duckdb_record(sample, interval) for sample in samples),
            retention_days,
            at=at,
        )
        refresh_duck_rollups(analytics, keys, cutoff)
        analytics.commit()
    except BaseException:
        analytics.rollback()
        raise
    return [printer_id for printer_id, _ in keys]
