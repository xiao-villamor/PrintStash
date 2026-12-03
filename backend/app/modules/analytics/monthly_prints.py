"""Build the monthly print report from a live source snapshot in DuckDB."""

import json
from dataclasses import dataclass
from datetime import date, datetime

import duckdb
from sqlalchemy import func, select
from sqlmodel import Session, col

from app.db.models import Collection, File, Model, Printer, PrintJob, PrintJobState
from app.db.scopes import live

_BATCH_SIZE = 4096
_TERMINAL_STATES = (
    PrintJobState.COMPLETED,
    PrintJobState.FAILED,
    PrintJobState.CANCELLED,
)


@dataclass(frozen=True)
class MonthlyPrinterTotals:
    month: date
    printer_id: int | None
    printer_name: str | None
    completed: int
    failed: int
    cancelled: int
    filament_g: float | None
    total_cost: float | None
    known_filament: int
    known_cost: int


def monthly_printer_totals(session: Session) -> list[MonthlyPrinterTotals]:
    """Report one UTC month per printer for an operator with direct DB access."""
    source = (
        select(
            col(PrintJob.id),
            col(PrintJob.printer_id),
            col(Printer.name).label("printer_name"),
            func.coalesce(col(PrintJob.finished_at), col(PrintJob.created_at)).label(
                "occurred_at"
            ),
            col(PrintJob.state),
            col(PrintJob.filament_g_effective).label("filament_g"),
            col(PrintJob.cost),
        )
        .select_from(PrintJob)
        .join(File, col(File.id) == PrintJob.file_id)
        .join(
            Model,
            (col(Model.id) == PrintJob.model_id) & (col(Model.id) == File.model_id),
        )
        .outerjoin(Collection, col(Collection.id) == Model.collection_id)
        .outerjoin(Printer, col(Printer.id) == PrintJob.printer_id)
        .where(
            live(PrintJob),
            live(File),
            live(Model),
            live(Collection),
            live(Printer),
            col(PrintJob.state).in_(_TERMINAL_STATES),
        )
        .execution_options(yield_per=_BATCH_SIZE)
    )
    with duckdb.connect(config={"enable_external_access": "false"}) as analytics:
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

        totals = analytics.execute("""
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
            GROUP BY month, printer_id, printer_name
            ORDER BY month, printer_id NULLS LAST
        """).fetchall()
    return [MonthlyPrinterTotals(*row) for row in totals]
