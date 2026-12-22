"""Portable snapshots of the non-reconstructible printer telemetry ledger."""

import hashlib
import json
from collections.abc import Iterator, Sequence
from dataclasses import astuple, dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol, TypeAlias

from pydantic import TypeAdapter

from app.core.time import ensure_utc
from app.modules.analytics.configuration import configured_analytics
from app.modules.analytics.duckdb_telemetry import ledger_projection
from app.modules.analytics.layout import TELEMETRY_LEDGER
from app.modules.analytics.rollups import rebuild_duck_rollups
from app.modules.analytics.telemetry import TelemetrySample

ARTIFACT = "printer-telemetry.jsonl"
_BATCH = 4096
_COLUMN_NAMES = tuple(column.name for column in TELEMETRY_LEDGER)


@dataclass(frozen=True)
class LedgerRow(TelemetrySample):
    """One archived ledger row: a sample and how long it covered."""

    # Absent from backups taken before the interval was recorded; those rows
    # were sampled every 5 seconds and restore as such.
    cadence_seconds: int | None = None


_R_SQL = TypeAdapter(LedgerRow)
_Row: TypeAlias = Sequence


def _json_value(value):
    return ensure_utc(value).isoformat() if isinstance(value, datetime) else value


def _write_rows(path: Path, batches: Iterator[Sequence[_Row]]) -> dict[str, int | str]:
    digest = hashlib.sha256()
    rows = 0
    with path.open("wb") as file:
        for batch in batches:
            for row in batch:
                record = dict(zip(_COLUMN_NAMES, map(_json_value, row), strict=True))
                encoded = (
                    json.dumps(record, allow_nan=False, separators=(",", ":")).encode()
                    + b"\n"
                )
                file.write(encoded)
                digest.update(encoded)
                rows += 1
    return {"size": path.stat().st_size, "sha256": digest.hexdigest(), "rows": rows}


def export_ledger(path: Path) -> dict[str, int | str] | None:
    config = configured_analytics()
    if config is None:
        return None
    if not config.path.is_file():
        return None
    from app.modules.analytics.duckdb_projection import connect

    with connect(config.path) as engine:
        if not engine.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name = 'printer_telemetry'"
        ).fetchone():
            return None
        columns = ledger_projection(engine, "printer_telemetry")
        cursor = engine.execute(
            f"SELECT {columns} FROM printer_telemetry ORDER BY printer_id, sampled_at"
        )
        return _write_rows(path, iter(lambda: cursor.fetchmany(_BATCH), []))


class LedgerLines(Protocol):
    """Anything a ledger can be read from, one bounded line at a time."""

    def readline(self, size: int, /) -> bytes: ...


def read_ledger_batches(path: Path) -> Iterator[list[LedgerRow]]:
    with path.open("rb") as file:
        yield from _ledger_batches(file)


def _ledger_batches(source: LedgerLines) -> Iterator[list[LedgerRow]]:
    batch: list[LedgerRow] = []
    previous: tuple[int, datetime] | None = None
    while line := source.readline(8192):
        if not line.endswith(b"\n"):
            raise RuntimeError("backup_telemetry_invalid")
        record = _R_SQL.validate_json(line)
        key = (record.printer_id, ensure_utc(record.sampled_at))
        if record.printer_id < 1 or (previous is not None and key <= previous):
            raise RuntimeError("backup_telemetry_invalid")
        previous = key
        batch.append(record)
        if len(batch) == _BATCH:
            yield batch
            batch = []
    if batch:
        yield batch


def validate_ledger(source: LedgerLines, count: int) -> None:
    """Refuse a ledger restore could not install.

    A timestamp whose UTC instant falls outside the calendar parses, and then
    raises ``OverflowError`` when it is converted.
    """
    try:
        actual = sum(len(batch) for batch in _ledger_batches(source))
    except (ValueError, OverflowError) as exc:
        raise RuntimeError("backup_telemetry_invalid") from exc
    if actual != count:
        raise RuntimeError("backup_telemetry_invalid")


def require_ledger_destination(path: Path | None) -> None:
    if path is not None and configured_analytics() is None:
        raise RuntimeError("backup_telemetry_destination_required")


def _record(row: LedgerRow) -> tuple:
    printer_id, sampled_at, *columns = astuple(row)
    return (printer_id, ensure_utc(sampled_at).replace(tzinfo=None), *columns)


def restore_ledger(path: Path | None) -> None:
    """Replace the live ledger. ``None`` is a backup without one, which empties it.

    A ledger that was there and is gone raises instead, and changes nothing.
    """
    config = configured_analytics()
    if config is None:
        if path is not None:
            raise RuntimeError("backup_telemetry_destination_required")
        return
    if path is None and not config.path.is_file():
        return
    from app.modules.analytics.duckdb_projection import connect
    from app.modules.analytics.duckdb_telemetry import (
        clear_duckdb_ledger,
        ensure_duckdb_ledger,
        insert_duckdb_records,
    )
    from app.modules.analytics.telemetry import _ensure_duckdb_retention

    batches = read_ledger_batches(path) if path is not None else iter(())
    config.path.parent.mkdir(parents=True, exist_ok=True)
    with connect(config.path) as engine:
        engine.begin()
        try:
            ensure_duckdb_ledger(engine)
            clear_duckdb_ledger(engine)
            _ensure_duckdb_retention(engine)
            engine.execute("DELETE FROM printer_telemetry_retention")
            for batch in batches:
                insert_duckdb_records(engine, [_record(row) for row in batch])
            rebuild_duck_rollups(engine)
            engine.commit()
        except BaseException:
            engine.rollback()
            raise
