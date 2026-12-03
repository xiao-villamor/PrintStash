"""ClickHouse adapter for the revisioned print-job projection."""

from collections.abc import Sequence
from datetime import UTC, datetime

import clickhouse_connect
from clickhouse_connect.driver.client import Client
from sqlalchemy.engine import RowMapping
from sqlmodel import Session

from app.modules.analytics.configuration import ClickHouseConfig
from app.modules.analytics.print_facts import MonthlyPrinterTotals
from app.modules.analytics.projection import (
    PRINT_COLUMNS,
    SnapshotProof,
    print_job_snapshot,
    project_pending_print_jobs,
    source_proof,
)

_TABLE = "analytics_print_job"
_BUILD = "analytics_print_job_build"


def project_print_jobs(session: Session, client: Client) -> int:
    return project_pending_print_jobs(session, lambda rows: _apply(client, rows))


def connect(config: ClickHouseConfig) -> Client:
    return clickhouse_connect.get_client(
        host=config.host,
        port=config.port,
        database=config.database,
        username=config.username,
        password=config.password.get_secret_value(),
        secure=config.secure,
        connect_timeout=5,
        send_receive_timeout=30,
    )


def _ensure_table(client: Client, table: str) -> None:
    client.command(f"""
        CREATE TABLE IF NOT EXISTS {table} (
            id Int64,
            revision UInt64,
            printer_id Nullable(Int64),
            printer_name Nullable(String),
            occurred_at Nullable(DateTime64(6, 'UTC')),
            state Nullable(String),
            filament_g Nullable(Float64),
            cost Nullable(Float64),
            sign Int8
        )
        ENGINE = VersionedCollapsingMergeTree(sign, revision)
        ORDER BY id
        SETTINGS non_replicated_deduplication_window = 100
    """)


def _apply(client: Client, changes: Sequence[RowMapping]) -> None:
    _ensure_table(client, _TABLE)
    previous = client.query(
        """
        SELECT id, revision, printer_id, printer_name, occurred_at, state, filament_g, cost
        FROM analytics_print_job FINAL
        WHERE id IN %(ids)s AND sign = 1
        """,
        parameters={"ids": tuple(change["id"] for change in changes)},
    )
    existing = {row[0]: tuple(row) for row in previous.result_rows}
    writes = []
    for change in changes:
        prior = existing.get(change["id"])
        if prior is not None:
            if prior[1] >= change["revision"]:
                continue
            writes.append((*prior, -1))
        row = tuple(_utc(value) for value in (change[key] for key in PRINT_COLUMNS))
        # Keep the tombstone as the newest revision so replay cannot resurrect
        # a deleted job after the earlier state and its cancellation merge.
        writes.append((*row, 1))
    if writes:
        client.insert(
            _TABLE,
            writes,
            column_names=(*PRINT_COLUMNS, "sign"),
            settings={"insert_deduplicate": 1},
        )


def projection_exists(client: Client) -> bool:
    return bool(client.command("EXISTS TABLE analytics_print_job"))


def rebuild_print_projection(session: Session, client: Client) -> int:
    """Build and check a shadow table before exchanging it with the active one."""
    _ensure_table(client, _TABLE)
    allocated = client.query("""
        SELECT coalesce(sum(bytes_on_disk), 0)
        FROM system.parts
        WHERE database = currentDatabase() AND table = 'analytics_print_job' AND active
    """).result_rows[0][0]
    free = client.query("SELECT min(free_space) FROM system.disks").result_rows[0][0]
    if free < allocated:
        raise RuntimeError("Insufficient disk space to rebuild print analytics")
    client.command("DROP TABLE IF EXISTS analytics_print_job_build SYNC")
    _ensure_table(client, _BUILD)
    expected = SnapshotProof()
    with session.execute(print_job_snapshot()) as rows:
        for batch in rows.mappings().partitions():
            client.insert(
                _BUILD,
                [(*(_utc(row[key]) for key in PRINT_COLUMNS), 1) for row in batch],
                column_names=(*PRINT_COLUMNS, "sign"),
            )
            expected.add(tuple(row[key] for key in PRINT_COLUMNS) for row in batch)
    actual = SnapshotProof()
    with client.query_row_block_stream(
        f"SELECT {', '.join(PRINT_COLUMNS)} FROM analytics_print_job_build ORDER BY id"
    ) as blocks:
        for block in blocks:
            actual.add(block)
    if not expected.covers(actual):
        raise RuntimeError(
            "The rebuilt print projection does not match the source snapshot"
        )
    client.command("EXCHANGE TABLES analytics_print_job AND analytics_print_job_build")
    client.command("DROP TABLE analytics_print_job_build SYNC")
    return expected.count


def _utc(value):
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def projection_matches(session: Session, client: Client) -> bool:
    expected = source_proof(session)
    actual = SnapshotProof()
    with client.query_row_block_stream(
        f"SELECT {', '.join(PRINT_COLUMNS)} FROM analytics_print_job FINAL "
        "WHERE sign = 1 AND state IS NOT NULL ORDER BY id"
    ) as blocks:
        for block in blocks:
            actual.add(block)
    return expected.covers(actual)


def projected_monthly_totals(
    client: Client, *, limit: int | None = None, offset: int = 0
) -> list[MonthlyPrinterTotals]:
    query = """
        SELECT toDate(toStartOfMonth(occurred_at)) AS month,
               printer_id,
               printer_name,
               countIf(state = 'completed') AS completed,
               countIf(state = 'failed') AS failed,
               countIf(state = 'cancelled') AS cancelled,
               if(known_filament = 0, NULL, roundBankers(sumIf(filament_g, state = 'completed'), 2)),
               if(known_cost = 0, NULL, roundBankers(sumIf(cost, state = 'completed'), 4)),
               countIf(state = 'completed' AND filament_g IS NOT NULL) AS known_filament,
               countIf(state = 'completed' AND cost IS NOT NULL) AS known_cost
        FROM analytics_print_job FINAL
        WHERE sign = 1 AND state IS NOT NULL
        GROUP BY month, printer_id, printer_name
        ORDER BY month, printer_id NULLS LAST
    """
    report = (
        client.query(query)
        if limit is None
        else client.query(
            query + " LIMIT %(limit)s OFFSET %(offset)s",
            parameters={"limit": limit, "offset": offset},
        )
    )
    return [MonthlyPrinterTotals(*row) for row in report.result_rows]
