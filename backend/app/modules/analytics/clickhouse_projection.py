"""ClickHouse adapter for the revisioned print-job projection."""

from collections.abc import Sequence
from datetime import UTC, datetime
from enum import StrEnum
from functools import partial
from hashlib import sha256

import clickhouse_connect
from clickhouse_connect.driver.client import Client
from sqlalchemy.engine import RowMapping
from sqlmodel import Session

from app.modules.analytics.configuration import ClickHouseConfig
from app.modules.analytics.generation import INSUFFICIENT_PROJECTION_SPACE
from app.modules.analytics.layout import PRINT_FACT, Dialect, physical_columns
from app.modules.analytics.metrics import monthly_print_query
from app.modules.analytics.outcomes import (
    CLICKHOUSE_COMBO_CUBE,
    CLICKHOUSE_COMBO_GROUPS,
)
from app.modules.analytics.print_facts import MonthlyPrinterTotals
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

_TABLE = "analytics_print_job"
_BUILD = "analytics_print_job_build"


def project_print_jobs(session: Session, client: Client) -> int:
    return project_pending_print_jobs(session, lambda rows: _apply(client, rows))


class QueryClass(StrEnum):
    INTERACTIVE = "interactive"
    DRILLDOWN = "drilldown"
    SERIES = "series"
    LOOKUP = "lookup"
    BATCH = "batch"


_QUERY_BUDGETS = {
    QueryClass.INTERACTIVE: (4, 5, 256 * 1024**2),
    QueryClass.DRILLDOWN: (2, 5, 128 * 1024**2),
    QueryClass.SERIES: (2, 5, 256 * 1024**2),
    QueryClass.LOOKUP: (1, 2, 64 * 1024**2),
    QueryClass.BATCH: (1, 30, 256 * 1024**2),
}


def connect(config: ClickHouseConfig, *, read: QueryClass | None = None) -> Client:
    account = (
        config.reader if read is not None and config.reader is not None else config
    )
    query_settings: dict[str, int] = {}
    if read is not None:
        threads, timeout, memory = _QUERY_BUDGETS[read]
        query_settings = {
            "max_threads": threads,
            "max_execution_time": timeout,
            "max_memory_usage": memory,
        }
    return clickhouse_connect.get_client(
        host=config.host,
        port=config.port,
        database=config.database,
        username=account.username,
        password=account.password.get_secret_value(),
        secure=config.secure,
        connect_timeout=5,
        send_receive_timeout=30,
        settings=query_settings,
    )


# Signed measures can be combined before ClickHouse merges old versions.
_MONTHLY_AGGREGATE = """
    SELECT toDate(toStartOfMonth(occurred_at)) AS month, printer_id, printer_name,
           sumIf(sign, state = 'completed') AS completed,
           sumIf(sign, state = 'failed') AS failed,
           sumIf(sign, state = 'cancelled') AS cancelled,
           sumIf(sign * ifNull(filament_g, 0), state = 'completed') AS filament_sum,
           sumIf(sign * ifNull(cost, 0), state = 'completed') AS cost_sum,
           sumIf(sign, state = 'completed' AND isNotNull(filament_g)) AS known_filament,
           sumIf(sign, state = 'completed' AND isNotNull(cost)) AS known_cost
"""
_MONTHLY_GROUPS = "GROUP BY month, printer_id, printer_name"


def print_table_ddl(table: str) -> str:
    return f"""
        CREATE TABLE IF NOT EXISTS {table} (
            {physical_columns(PRINT_FACT, Dialect.CLICKHOUSE)},
            sign Int8,
            INDEX by_printer printer_id TYPE set(1000) GRANULARITY 4,
            INDEX by_model model_id TYPE bloom_filter GRANULARITY 4,
            INDEX by_occurrence occurred_at TYPE minmax GRANULARITY 4,
            PROJECTION by_printer_month ({_MONTHLY_AGGREGATE} {_MONTHLY_GROUPS}),
            PROJECTION combo_outcomes ({CLICKHOUSE_COMBO_CUBE} {CLICKHOUSE_COMBO_GROUPS})
        )
        ENGINE = VersionedCollapsingMergeTree(sign, revision)
        ORDER BY id
        SETTINGS non_replicated_deduplication_window = 100,
                 deduplicate_merge_projection_mode = 'rebuild', allow_nullable_key = 1
    """


def _ensure_table(client: Client, table: str) -> None:
    client.command(print_table_ddl(table))


def _apply(client: Client, changes: Sequence[RowMapping]) -> None:
    _ensure_table(client, _TABLE)
    _apply_changes(client, _TABLE, PRINT_COLUMNS, changes)


def _apply_changes(
    client: Client, table: str, columns: tuple[str, ...], changes: Sequence[RowMapping]
) -> None:
    previous = client.query(
        f"""
        SELECT {", ".join(columns)}
        FROM {table} FINAL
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
        row = tuple(_utc(value) for value in (change[key] for key in columns))
        # Keep the tombstone as the newest revision so replay cannot resurrect
        # a deleted job after the earlier state and its cancellation merge.
        writes.append((*row, 1))
    if writes:
        identity = sorted((change["id"], change["revision"]) for change in changes)
        token = sha256(repr(identity).encode()).hexdigest()
        client.insert(
            table,
            writes,
            column_names=(*columns, "sign"),
            settings={"insert_deduplicate": 1, "insert_deduplication_token": token},
        )


def projection_exists(client: Client) -> bool:
    names = {
        name for (name,) in client.query("SHOW TABLES LIKE 'analytics_%'").result_rows
    }
    return {_TABLE, *(analytics_table(table) for table in STATISTICS_TABLES)} <= names


def rebuild_print_projection(session: Session, client: Client) -> int:
    """Build and check a shadow table before exchanging it with the active one."""
    _ensure_table(client, _TABLE)
    names = (_TABLE, *(analytics_table(table) for table in STATISTICS_TABLES))
    allocated = client.query(
        """
        SELECT coalesce(sum(bytes_on_disk), 0)
        FROM system.parts
        WHERE database = currentDatabase() AND table IN %(tables)s AND active
        """,
        parameters={"tables": names},
    ).result_rows[0][0]
    free = client.query("SELECT min(free_space) FROM system.disks").result_rows[0][0]
    if free < allocated:
        raise RuntimeError(INSUFFICIENT_PROJECTION_SPACE)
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
    for table in STATISTICS_TABLES:
        _build_statistics_table(session, client, table)
    # Every shadow has been checked before publishing the replacement. The
    # source generation marker advances only after all exchanges succeed.
    for table in STATISTICS_TABLES:
        name = analytics_table(table)
        client.command(f"EXCHANGE TABLES {name} AND {name}_build")
        client.command(f"DROP TABLE {name}_build SYNC")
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
    return expected.covers(actual) and all(
        _matches_statistics_table(session, client, table, analytics_table(table))
        for table in STATISTICS_TABLES
    )


def live_monthly_query() -> str:
    return (
        "WITH live_print_job AS (SELECT * FROM analytics_print_job FINAL WHERE sign = 1) "
        + monthly_print_query(Dialect.CLICKHOUSE)
    )


def signed_monthly_query() -> str:
    return f"""
        SELECT month, printer_id, printer_name, completed, failed, cancelled,
               if(known_filament > 0, roundBankers(filament_sum, 2), NULL) AS filament_g,
               if(known_cost > 0, roundBankers(cost_sum, 4), NULL) AS total_cost,
               known_filament, known_cost
        FROM ({_MONTHLY_AGGREGATE} FROM analytics_print_job {_MONTHLY_GROUPS})
        WHERE completed + failed + cancelled > 0
        ORDER BY month, printer_id NULLS LAST
    """


def projected_monthly_totals(
    client: Client, *, limit: int | None = None, offset: int = 0
) -> list[MonthlyPrinterTotals]:
    query = signed_monthly_query()
    report = (
        client.query(query)
        if limit is None
        else client.query(
            query + " LIMIT %(limit)s OFFSET %(offset)s",
            parameters={"limit": limit, "offset": offset},
        )
    )
    return [MonthlyPrinterTotals(*row) for row in report.result_rows]


def statistics_table_ddl(name: str, table: FactTable) -> str:
    return f"""
        CREATE TABLE IF NOT EXISTS {name} (
            {physical_columns(table.columns, Dialect.CLICKHOUSE)},
            sign Int8,
            CONSTRAINT live_values {table.live_check}
        )
        ENGINE = VersionedCollapsingMergeTree(sign, revision)
        ORDER BY id
        SETTINGS non_replicated_deduplication_window = 100
    """


def _upsert_statistics(
    client: Client, name: str, table: FactTable, rows: Sequence[RowMapping]
) -> None:
    client.command(statistics_table_ddl(name, table))
    _apply_changes(client, name, table.names, rows)


def project_statistics(session: Session, client: Client) -> int:
    return sum(
        project_pending(
            session,
            table,
            partial(_upsert_statistics, client, analytics_table(table), table),
        )
        for table in STATISTICS_TABLES
    )


def _matches_statistics_table(
    session: Session,
    client: Client,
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
    with client.query_row_block_stream(
        f"SELECT {', '.join(table.names)} FROM {name} FINAL WHERE sign = 1 AND present ORDER BY id"
    ) as blocks:
        for block in blocks:
            actual.add(block)
    return expected.covers(actual)


def _build_statistics_table(session: Session, client: Client, table: FactTable) -> None:
    name = analytics_table(table)
    build = f"{name}_build"
    client.command(f"DROP TABLE IF EXISTS {build} SYNC")
    client.command(statistics_table_ddl(build, table))
    expected = SnapshotProof()
    with session.execute(snapshot(table)) as rows:
        for batch in rows.mappings().partitions():
            client.insert(
                build,
                [(*(_utc(row[key]) for key in table.names), 1) for row in batch],
                column_names=(*table.names, "sign"),
            )
            expected.add(tuple(row[key] for key in table.names) for row in batch)
    if not _matches_statistics_table(session, client, table, build, expected):
        raise RuntimeError(
            f"The rebuilt {name} projection does not match the source snapshot"
        )
    client.command(statistics_table_ddl(name, table))
