"""Incrementally project committed print jobs into an embedded DuckDB file."""

import json
import shutil
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

import duckdb
from sqlalchemy.engine import RowMapping
from sqlmodel import Session

from app.modules.analytics.monthly_prints import (
    DUCKDB_SETTINGS,
    MonthlyPrinterTotals,
    read_monthly_printer_totals,
)
from app.modules.analytics.projection import (
    PRINT_COLUMNS,
    SnapshotProof,
    print_job_snapshot,
    project_pending_print_jobs,
    source_proof,
)


def connect(path: Path):
    return duckdb.connect(str(path), config=DUCKDB_SETTINGS)


def project_print_jobs(session: Session, path: Path) -> int:
    """Apply one bounded batch; the caller commits source acknowledgements."""
    return project_pending_print_jobs(session, lambda rows: _apply(path, rows))


def _apply(path: Path, rows: Sequence[RowMapping]) -> None:
    with connect(path) as analytics:
        _ensure_table(analytics, "print_job")
        _upsert(analytics, "print_job", rows)


def _ensure_table(analytics, table: str) -> None:
    analytics.execute(f"""
        CREATE TABLE IF NOT EXISTS {table} (
            id BIGINT PRIMARY KEY,
            revision BIGINT NOT NULL,
            printer_id BIGINT,
            printer_name VARCHAR,
            occurred_at TIMESTAMP,
            state VARCHAR CHECK (state IN ('completed', 'failed', 'cancelled')),
            filament_g DOUBLE,
            cost DOUBLE,
            CHECK ((state IS NULL) = (occurred_at IS NULL))
        )
    """)


def _upsert(analytics, table: str, rows: Sequence[RowMapping]) -> None:
    payload = json.dumps(
        [dict(row) for row in rows], default=datetime.isoformat, allow_nan=False
    )
    analytics.execute(
        f"""
        INSERT INTO {table}
        SELECT job.*
        FROM (
            SELECT unnest(CAST(?::JSON AS STRUCT(
                id BIGINT, revision BIGINT, printer_id BIGINT, printer_name VARCHAR,
                occurred_at TIMESTAMP, state VARCHAR, filament_g DOUBLE, cost DOUBLE
            )[])) AS job
        )
        ON CONFLICT (id) DO UPDATE SET
            revision = excluded.revision,
            printer_id = excluded.printer_id,
            printer_name = excluded.printer_name,
            occurred_at = excluded.occurred_at,
            state = excluded.state,
            filament_g = excluded.filament_g,
            cost = excluded.cost
        WHERE excluded.revision > {table}.revision
        """,
        [payload],
    )


def rebuild_print_projection(session: Session, path: Path) -> int:
    """Replace the active projection only after the new snapshot is complete."""
    if path.exists() and shutil.disk_usage(path.parent).free < path.stat().st_size:
        raise RuntimeError("Insufficient disk space to rebuild print analytics")
    source = print_job_snapshot()
    expected = SnapshotProof()
    with connect(path) as analytics:
        analytics.begin()
        try:
            _ensure_table(analytics, "print_job_build")
            with session.execute(source) as rows:
                for batch in rows.mappings().partitions():
                    _upsert(analytics, "print_job_build", batch)
                    expected.add(
                        tuple(row[key] for key in PRINT_COLUMNS) for row in batch
                    )
            actual = SnapshotProof()
            cursor = analytics.execute(
                f"SELECT {', '.join(PRINT_COLUMNS)} FROM print_job_build ORDER BY id"
            )
            while batch := cursor.fetchmany(4096):
                actual.add(batch)
            if not expected.covers(actual):
                raise RuntimeError(
                    "The rebuilt print projection does not match the source snapshot"
                )
            analytics.execute("DROP TABLE IF EXISTS print_job")
            analytics.execute("ALTER TABLE print_job_build RENAME TO print_job")
            analytics.commit()
        except BaseException:
            analytics.rollback()
            raise
    return expected.count


def projection_matches(session: Session, path: Path) -> bool:
    with connect(path) as analytics:
        if not analytics.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = 'main' AND table_name = 'print_job'"
        ).fetchall()[0][0]:
            return False
        actual = SnapshotProof()
        cursor = analytics.execute(
            f"SELECT {', '.join(PRINT_COLUMNS)} FROM print_job "
            "WHERE state IS NOT NULL ORDER BY id"
        )
        while batch := cursor.fetchmany(4096):
            actual.add(batch)
    return source_proof(session).covers(actual)


def projected_monthly_totals(
    path: Path, *, limit: int | None = None, offset: int = 0
) -> list[MonthlyPrinterTotals]:
    """Read the persisted aggregate for an operator-owned projection."""
    with connect(path) as analytics:
        return read_monthly_printer_totals(analytics, limit=limit, offset=offset)
