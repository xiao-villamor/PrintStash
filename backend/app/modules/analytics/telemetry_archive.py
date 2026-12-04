"""Portable snapshots of the non-reconstructible printer telemetry ledger."""

import hashlib
import json
from collections.abc import Iterator, Sequence
from dataclasses import astuple
from datetime import datetime
from pathlib import Path
from typing import TypeAlias

from pydantic import TypeAdapter

from app.core.time import ensure_utc
from app.modules.analytics.configuration import DuckDBConfig, configured_analytics
from app.modules.analytics.rollups import rebuild_duck_rollups
from app.modules.analytics.telemetry import TelemetrySample

ARTIFACT = "printer-telemetry.jsonl"
_BATCH = 4096
_COLUMNS = "printer_id, sampled_at, state, print_job_id, nozzle_c, bed_c, chamber_c, progress, fan, speed"
_COLUMN_NAMES = tuple(_COLUMNS.split(", "))
_SELECT = f"SELECT {_COLUMNS} FROM printer_telemetry ORDER BY printer_id, sampled_at"
_R_SQL = TypeAdapter(TelemetrySample)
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
    if isinstance(config, DuckDBConfig):
        if not config.path.is_file():
            return None
        from app.modules.analytics.duckdb_projection import connect

        with connect(config.path) as engine:
            if not engine.sql(
                "SELECT 1 FROM information_schema.tables WHERE table_name = 'printer_telemetry'"
            ).fetchone():
                return None
            cursor = engine.execute(_SELECT)
            return _write_rows(path, iter(lambda: cursor.fetchmany(_BATCH), []))
    from app.modules.analytics.clickhouse_projection import connect

    with connect(config) as client:
        if not client.command("EXISTS TABLE printer_telemetry"):
            return None
        with client.query_row_block_stream(_SELECT) as batches:
            return _write_rows(path, iter(batches))


def read_ledger_batches(path: Path) -> Iterator[list[TelemetrySample]]:
    batch: list[TelemetrySample] = []
    previous: tuple[int, datetime] | None = None
    with path.open("rb") as file:
        while line := file.readline(8192):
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


def validate_ledger(path: Path, count: int) -> None:
    try:
        actual = sum(len(batch) for batch in read_ledger_batches(path))
    except ValueError as exc:
        raise RuntimeError("backup_telemetry_invalid") from exc
    if actual != count:
        raise RuntimeError("backup_telemetry_invalid")


def require_ledger_destination(path: Path) -> None:
    if path.exists() and configured_analytics() is None:
        raise RuntimeError("backup_telemetry_destination_required")


def restore_ledger(path: Path) -> None:
    config = configured_analytics()
    if config is None:
        require_ledger_destination(path)
        return
    batches = read_ledger_batches(path) if path.exists() else iter(())
    if isinstance(config, DuckDBConfig):
        if not path.exists() and not config.path.is_file():
            return
        from app.modules.analytics.duckdb_projection import connect
        from app.modules.analytics.duckdb_telemetry import (
            clear_duckdb_ledger,
            ensure_duckdb_ledger,
            insert_duckdb_records,
        )
        from app.modules.analytics.telemetry import (
            _ensure_duckdb_retention,
            duckdb_record,
        )

        config.path.parent.mkdir(parents=True, exist_ok=True)
        with connect(config.path) as engine:
            engine.begin()
            try:
                ensure_duckdb_ledger(engine)
                clear_duckdb_ledger(engine)
                _ensure_duckdb_retention(engine)
                engine.execute("DELETE FROM printer_telemetry_retention")
                for batch in batches:
                    insert_duckdb_records(
                        engine, [duckdb_record(sample) for sample in batch]
                    )
                rebuild_duck_rollups(engine)
                engine.commit()
            except BaseException:
                engine.rollback()
                raise
    else:
        from app.db.session import get_session_factory
        from app.modules.analytics.clickhouse_projection import connect
        from app.modules.analytics.retention import retention_days
        from app.modules.analytics.telemetry import ensure_clickhouse_ledger

        with get_session_factory().scoped_session() as session:
            days = retention_days(session)
        with connect(config) as client:
            if not path.exists() and not client.command(
                "EXISTS TABLE printer_telemetry"
            ):
                return
            client.command("DROP TABLE IF EXISTS printer_telemetry_restore SYNC")
            ensure_clickhouse_ledger(client, days)
            ensure_clickhouse_ledger(
                client,
                days,
                table="printer_telemetry_restore",
            )
            for batch in batches:
                client.insert(
                    "printer_telemetry_restore",
                    [astuple(sample) for sample in batch],
                    column_names=_COLUMN_NAMES,
                )
            client.command(
                "EXCHANGE TABLES printer_telemetry AND printer_telemetry_restore"
            )
            client.command("DROP TABLE printer_telemetry_restore SYNC")
