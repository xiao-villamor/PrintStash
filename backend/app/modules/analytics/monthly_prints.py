"""Build the monthly print report from a live source snapshot in DuckDB."""

import json
from datetime import datetime

import duckdb
from sqlmodel import Session

from app.modules.analytics.print_facts import MonthlyPrinterTotals, live_terminal_prints

_BATCH_SIZE = 4096
DUCKDB_SETTINGS: dict[str, str | bool | int | float | list[str]] = {
    "enable_external_access": "false",
    "autoinstall_known_extensions": "false",
    "autoload_known_extensions": "false",
    "lock_configuration": "true",
}


def monthly_printer_totals(session: Session) -> list[MonthlyPrinterTotals]:
    """Report one UTC month per printer for an operator with direct DB access."""
    source = live_terminal_prints().execution_options(yield_per=_BATCH_SIZE)
    with duckdb.connect(config=DUCKDB_SETTINGS) as analytics:
        analytics.execute("""
            CREATE TABLE print_job (
                id BIGINT PRIMARY KEY,
                printer_id BIGINT,
                printer_name VARCHAR,
                occurred_at TIMESTAMP NOT NULL,
                state VARCHAR NOT NULL CHECK (state IN ('completed', 'failed', 'cancelled')),
                filament_g DOUBLE,
                cost DOUBLE
            )
        """)
        with session.execute(source) as rows:
            for batch in rows.mappings().partitions():
                # Bind once per batch. Passing arrays binds every element
                # individually and dominates the time to load the report.
                payload = json.dumps(
                    [dict(row) for row in batch],
                    default=datetime.isoformat,
                    allow_nan=False,
                )
                analytics.execute(
                    """
                    INSERT INTO print_job
                    SELECT job.*
                    FROM (
                        SELECT unnest(CAST(?::JSON AS STRUCT(
                            id BIGINT, printer_id BIGINT, printer_name VARCHAR,
                            occurred_at TIMESTAMP, state VARCHAR, filament_g DOUBLE, cost DOUBLE
                        )[])) AS job
                    )
                    """,
                    [payload],
                )

        return read_monthly_printer_totals(analytics)


def read_monthly_printer_totals(
    analytics: duckdb.DuckDBPyConnection,
    *,
    limit: int | None = None,
    offset: int = 0,
) -> list[MonthlyPrinterTotals]:
    query = """
        SELECT date_trunc('month', occurred_at)::DATE AS month,
               printer_id,
               printer_name,
               count(*) FILTER (WHERE state = 'completed'),
               count(*) FILTER (WHERE state = 'failed'),
               count(*) FILTER (WHERE state = 'cancelled'),
               round_even(fsum(filament_g) FILTER (WHERE state = 'completed'), 2),
               round_even(fsum(cost) FILTER (WHERE state = 'completed'), 4),
               count(filament_g) FILTER (WHERE state = 'completed'),
               count(cost) FILTER (WHERE state = 'completed')
        FROM print_job
        WHERE state IS NOT NULL
        GROUP BY month, printer_id, printer_name
        ORDER BY month, printer_id NULLS LAST
    """
    totals = (
        analytics.execute(query)
        if limit is None
        else analytics.execute(query + " LIMIT ? OFFSET ?", [limit, offset])
    )
    return [MonthlyPrinterTotals(*row) for row in totals.fetchall()]
