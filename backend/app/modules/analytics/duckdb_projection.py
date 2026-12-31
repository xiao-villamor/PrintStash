"""Incrementally project committed print jobs into an embedded DuckDB file."""

import atexit
import json
import logging
import shutil
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from threading import Lock

import duckdb
from sqlalchemy.engine import RowMapping
from sqlmodel import Session

from app.core.time import ensure_utc
from app.db.models import PrintJobState
from app.modules.analytics.cost_projection import (
    committed_cost_snapshot,
    cost_tables_match,
    has_cost_layout,
    publish_cost_tables,
    replace_cost_owners,
    stage_cost_tables,
)
from app.modules.analytics.generation import INSUFFICIENT_PROJECTION_SPACE
from app.modules.analytics.layout import (
    ID_LIST,
    PRINT_FACT,
    ColumnLayout,
    id_list,
    physical_columns,
)
from app.modules.analytics.metrics import monthly_print_query
from app.modules.analytics.monthly_prints import (
    DUCKDB_SETTINGS,
    MonthlyPrinterTotals,
    read_monthly_printer_totals,
)
from app.modules.analytics.outbox import CostChanges
from app.modules.analytics.outcomes import (
    duck_affected_combos,
    duck_build_outcomes,
    duck_refresh_outcomes,
)
from app.modules.analytics.print_facts import DashboardPrint
from app.modules.analytics.projection import (
    PRINT_COLUMNS,
    SnapshotProof,
    print_job_snapshot,
    project_pending_print_jobs,
    source_proof,
)
from app.modules.analytics.statistics_facts import STATISTICS_TABLES, FactTable
from app.modules.analytics.statistics_projection import (
    analytics_table,
    project_pending,
    snapshot,
)


@dataclass(frozen=True)
class _OpenVault:
    path: Path
    identity: tuple[int, int] | None
    engine: duckdb.DuckDBPyConnection


_open_vault: _OpenVault | None = None
_connection_lock = Lock()
_cost_writer_lock = Lock()


def _file_identity(path: Path) -> tuple[int, int] | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino


@atexit.register
def close_analytics_database() -> None:
    global _open_vault
    with _connection_lock:
        if _open_vault is not None:
            _open_vault.engine.close()
            _open_vault = None


logger = logging.getLogger(__name__)

REPLAYED_RECORDS_LIMIT = 1000
VAULT_SETTINGS = {
    **DUCKDB_SETTINGS,
    "checkpoint_threshold": "16MiB",
    "wal_autocheckpoint_entries": REPLAYED_RECORDS_LIMIT,
}


def _open_engine(path: Path) -> duckdb.DuckDBPyConnection:
    pending_log = path.with_name(f"{path.name}.wal").exists()
    engine = duckdb.connect(str(path), config=VAULT_SETTINGS)
    if pending_log:
        # Closing does not reliably fold a replayed log back into the file,
        # and an unclean exit never does, so the next open would replay it
        # again. Checkpoint once while no cursor exists. The replayed rows are
        # already readable, so a failed checkpoint only defers the saving.
        try:
            engine.execute("CHECKPOINT")
        except duckdb.Error:
            logger.warning("analytics: could not checkpoint %s", path, exc_info=True)
            engine.close()
            return duckdb.connect(str(path), config=VAULT_SETTINGS)
    return engine


@contextmanager
def connect(path: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    """Reuse the vault's connection and give each caller an independent cursor."""
    global _open_vault
    with _connection_lock:
        if (
            _open_vault is None
            or _open_vault.path != path
            or _open_vault.identity != _file_identity(path)
        ):
            if _open_vault is not None:
                _open_vault.engine.close()
                _open_vault = None
            engine = _open_engine(path)
            _open_vault = _OpenVault(path, _file_identity(path), engine)
        cursor = _open_vault.engine.cursor()
    with cursor:
        yield cursor


def project_print_jobs(session: Session, path: Path) -> int:
    """Apply one bounded batch; the caller commits source acknowledgements."""
    return project_pending_print_jobs(session, lambda rows: _apply(path, rows))


def _apply(path: Path, rows: Sequence[RowMapping]) -> None:
    with connect(path) as analytics:
        analytics.begin()
        try:
            _ensure_table(analytics, "print_job")
            ids = [row["id"] for row in rows]
            previous = _affected_months(analytics, ids)
            combos = duck_affected_combos(analytics, ids)
            _upsert(analytics, "print_job", rows)
            if _table_exists(analytics, "print_job_monthly"):
                _refresh_months(analytics, previous | _affected_months(analytics, ids))
            else:
                _build_monthly(analytics)
            if _table_exists(analytics, "combo_outcomes"):
                duck_refresh_outcomes(
                    analytics, combos | duck_affected_combos(analytics, ids)
                )
            else:
                duck_build_outcomes(analytics)
            analytics.commit()
        except BaseException:
            analytics.rollback()
            raise


def _table_exists(analytics, table: str) -> bool:
    return bool(
        analytics.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = 'main' AND table_name = ?",
            [table],
        ).fetchall()[0][0]
    )


def _affected_months(analytics, ids: list[int]) -> set:
    return {
        row[0]
        for row in analytics.execute(
            "SELECT DISTINCT date_trunc('month', occurred_at)::DATE FROM print_job "
            f"WHERE id IN (SELECT unnest({ID_LIST})) AND occurred_at IS NOT NULL",
            [id_list(ids)],
        ).fetchall()
    }


def _build_monthly(analytics) -> None:
    analytics.execute("DROP TABLE IF EXISTS print_job_monthly")
    analytics.execute("CREATE TABLE print_job_monthly AS " + monthly_print_query())


def _refresh_months(analytics, months: set) -> None:
    if not months:
        return
    selected = [sorted(months)]
    analytics.execute(
        "DELETE FROM print_job_monthly WHERE month IN (SELECT unnest(?::DATE[]))",
        selected,
    )
    analytics.execute(
        "INSERT INTO print_job_monthly WITH print_job AS (SELECT * FROM main.print_job "
        "WHERE date_trunc('month', occurred_at)::DATE IN (SELECT unnest(?::DATE[]))) "
        + monthly_print_query(),
        selected,
    )


def _ensure_table(analytics, table: str) -> None:
    analytics.execute(f"""
        CREATE TABLE IF NOT EXISTS {table} (
            {physical_columns(PRINT_FACT)},
            PRIMARY KEY (id),
            CHECK (state IN ('completed', 'failed', 'cancelled')),
            CHECK ((state IS NULL) = (occurred_at IS NULL))
        )
    """)


def _upsert(
    analytics,
    table: str,
    rows: Sequence[RowMapping],
    columns: tuple[ColumnLayout, ...] = PRINT_FACT,
) -> None:
    payload = json.dumps(
        [{column.name: row[column.name] for column in columns} for row in rows],
        default=datetime.isoformat,
        allow_nan=False,
    )
    structure = ", ".join(f"{item.name} {item.duckdb}" for item in columns)
    update = ", ".join(
        f"{column.name} = excluded.{column.name}" for column in columns[1:]
    )
    analytics.execute(
        f"""
        INSERT INTO {table}
        SELECT job.*
        FROM (SELECT unnest(CAST(?::JSON AS STRUCT({structure})[])) AS job)
        ON CONFLICT (id) DO UPDATE SET {update}
        WHERE excluded.revision > {table}.revision
        """,
        [payload],
    )


def _require_projection_space(path: Path) -> None:
    if path.exists() and shutil.disk_usage(path.parent).free < path.stat().st_size:
        raise RuntimeError(INSUFFICIENT_PROJECTION_SPACE)


def rebuild_print_projection(session: Session, path: Path) -> int:
    """Replace the active projection only after the new snapshot is complete."""
    _require_projection_space(path)
    source = print_job_snapshot()
    expected = SnapshotProof()
    # Serialize cost writers before pinning the SQL snapshot. A slower reader
    # must not publish an older snapshot over a newer refresh.
    with (
        _cost_writer_lock,
        committed_cost_snapshot(session),
        connect(path) as analytics,
    ):
        analytics.begin()
        try:
            stage_cost_tables(session, analytics)
            publish_cost_tables(analytics)
            for table in STATISTICS_TABLES:
                _rebuild_statistics_table(session, analytics, table)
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
            _build_monthly(analytics)
            duck_build_outcomes(analytics)
            analytics.execute(
                "CREATE INDEX analytics_by_printer ON print_job (printer_id)"
            )
            analytics.execute("CREATE INDEX analytics_by_model ON print_job (model_id)")
            analytics.commit()
        except BaseException:
            analytics.rollback()
            raise
    return expected.count


def projection_matches(session: Session, path: Path) -> bool:
    with connect(path) as analytics:
        if not _table_exists(analytics, "print_job"):
            return False
        actual = SnapshotProof()
        cursor = analytics.execute(
            f"SELECT {', '.join(PRINT_COLUMNS)} FROM print_job "
            "WHERE state IS NOT NULL OR dispatch_ended_at IS NOT NULL ORDER BY id"
        )
        while batch := cursor.fetchmany(4096):
            actual.add(batch)
        legacy_matches = source_proof(session).covers(actual) and all(
            _table_exists(analytics, analytics_table(table))
            and _matches_statistics_table(
                session, analytics, table, analytics_table(table)
            )
            for table in STATISTICS_TABLES
        )
    return legacy_matches and _compare_cost_projection(session, path, publish=False)


def refresh_cost_projection(
    session: Session, path: Path, changes: CostChanges | None = None
) -> bool:
    """Reconcile the cost facts after commit, returning whether they changed.

    Named changes replace only those records' rows. Without them, or without
    installed cost tables, every fact is read again.

    The analytics scheduler or another serialized maintenance caller must
    supply a clean SQL session and the active, enabled DuckDB projection.
    """
    if not path.is_file():
        raise RuntimeError("analytics_cost_requires_active_projection")
    _require_projection_space(path)
    return not _compare_cost_projection(session, path, publish=True, changes=changes)


def _compare_cost_projection(
    session: Session,
    path: Path,
    *,
    publish: bool,
    changes: CostChanges | None = None,
) -> bool:
    with (
        _cost_writer_lock,
        committed_cost_snapshot(session),
        connect(path) as analytics,
    ):
        analytics.begin()
        try:
            if publish and not _table_exists(analytics, "print_job"):
                raise RuntimeError("analytics_cost_requires_active_projection")
            has_layout = has_cost_layout(analytics)
            if publish and has_layout and changes is not None:
                matches = not replace_cost_owners(session, analytics, changes)
            else:
                if publish or has_layout:
                    stage_cost_tables(session, analytics, temporary=not publish)
                matches = has_layout and cost_tables_match(analytics)
                if publish and not matches:
                    publish_cost_tables(analytics)
        except BaseException:
            analytics.rollback()
            raise
        if publish and not matches:
            analytics.commit()
        else:
            # Verification and an unchanged refresh discard the staged tables.
            analytics.rollback()
        return matches


def projected_monthly_totals(
    path: Path, *, limit: int | None = None, offset: int = 0
) -> list[MonthlyPrinterTotals]:
    """Read the persisted aggregate for an operator-owned projection."""
    with connect(path) as analytics:
        if not _table_exists(analytics, "print_job_monthly"):
            return read_monthly_printer_totals(analytics, limit=limit, offset=offset)
        query = "SELECT * FROM print_job_monthly ORDER BY month, printer_id NULLS LAST"
        cursor = (
            analytics.execute(query)
            if limit is None
            else analytics.execute(query + " LIMIT ? OFFSET ?", [limit, offset])
        )
        return [MonthlyPrinterTotals(*row) for row in cursor.fetchall()]


def _ensure_statistics_table(analytics, name: str, table: FactTable) -> None:
    analytics.execute(f"""
        CREATE TABLE IF NOT EXISTS {name} (
            {physical_columns(table.columns)},
            PRIMARY KEY (id),
            {table.live_check}
        )
    """)


def _matches_statistics_table(
    session: Session,
    analytics,
    table: FactTable,
    name: str,
    expected: SnapshotProof | None = None,
) -> bool:
    if expected is None:
        expected = SnapshotProof()
        with session.execute(snapshot(table)) as rows:
            expected.add(
                tuple(row[key] for key in table.names) for row in rows.mappings()
            )
    actual = SnapshotProof()
    cursor = analytics.execute(
        f"SELECT {', '.join(table.names)} FROM {name} WHERE present ORDER BY id"
    )
    while batch := cursor.fetchmany(4096):
        actual.add(batch)
    return expected.covers(actual)


def _rebuild_statistics_table(session: Session, analytics, table: FactTable) -> None:
    name = analytics_table(table)
    build = f"{name}_build"
    _ensure_statistics_table(analytics, build, table)
    expected = SnapshotProof()
    with session.execute(snapshot(table)) as rows:
        for batch in rows.mappings().partitions():
            _upsert(analytics, build, batch, table.columns)
            expected.add(tuple(row[key] for key in table.names) for row in batch)
    if not _matches_statistics_table(session, analytics, table, build, expected):
        raise RuntimeError(
            f"The rebuilt {name} projection does not match the source snapshot"
        )
    analytics.execute(f"DROP TABLE IF EXISTS {name}")
    analytics.execute(f"ALTER TABLE {build} RENAME TO {name}")


def project_statistics(session: Session, path: Path) -> int:
    with connect(path) as analytics:
        analytics.begin()
        try:
            count = 0
            for table in STATISTICS_TABLES:
                name = analytics_table(table)
                count += project_pending(
                    session, table, partial(_upsert_statistics, analytics, name, table)
                )
            analytics.commit()
        except BaseException:
            analytics.rollback()
            raise
    return count


def _upsert_statistics(
    analytics, name: str, table: FactTable, rows: Sequence[RowMapping]
) -> None:
    _ensure_statistics_table(analytics, name, table)
    _upsert(analytics, name, rows, table.columns)


def dashboard_print_rows(
    path: Path, start_at: datetime | None, end_at: datetime
) -> list[DashboardPrint]:
    lower_bound = (
        ensure_utc(start_at).replace(tzinfo=None) if start_at is not None else None
    )
    upper_bound = ensure_utc(end_at).replace(tzinfo=None)
    with connect(path) as engine:
        rows = engine.execute(
            """
            SELECT job.state, job.cost, job.filament_g, job.filament_used_g,
                   job.actual_duration_s, job.occurred_at, model.collection_id,
                   job.model_id, model.name, collection.name, collection.path,
                   job.printer_id, job.printer_name,
                   coalesce(job.printer_name, job.recorded_printer_name),
                   job.material_type, job.material_brand, job.estimated_time_s,
                   job.started_at, job.finished_at, job.elapsed_known
            FROM print_job AS job
            LEFT JOIN analytics_model AS model ON model.id = job.model_id AND model.present
            LEFT JOIN analytics_collection AS collection
                ON collection.id = model.collection_id AND collection.present
            WHERE job.state IS NOT NULL AND (?::TIMESTAMP IS NULL OR job.occurred_at >= ?)
                AND job.occurred_at < ?
            ORDER BY job.id
            """,
            [lower_bound, lower_bound, upper_bound],
        ).fetchall()
    return [DashboardPrint(PrintJobState(state), *values) for state, *values in rows]
