"""Read and acknowledge a coherent batch for a declared Statistics table."""

from collections.abc import Callable, Sequence

from sqlalchemy import func, select
from sqlalchemy.engine import RowMapping
from sqlmodel import Session, col

from app.db.models import AnalyticsChange
from app.modules.analytics.outbox import PendingPrintJob, acknowledge, pending_query
from app.modules.analytics.statistics_facts import FactTable


def project_pending(
    session: Session, table: FactTable, write: Callable[[Sequence[RowMapping]], None]
) -> int:
    pending = pending_query(table.kind).cte("pending")
    source = table.rows().where(table.key.in_(select(pending.c.subject_id))).subquery()
    rows = (
        session.execute(
            select(
                pending.c.subject_id.label("id"),
                pending.c.revision,
                func.coalesce(source.c.present, False).label("present"),
                *(source.c[column.name] for column in table.values),
            )
            .select_from(pending)
            .outerjoin(source, source.c.id == pending.c.subject_id)
        )
        .mappings()
        .all()
    )
    if rows:
        write(rows)
        acknowledge(
            session,
            table.kind,
            [PendingPrintJob(row["id"], row["revision"]) for row in rows],
        )
    return len(rows)


def snapshot(table: FactTable):
    return (
        table.rows()
        .add_columns(func.coalesce(col(AnalyticsChange.revision), 0).label("revision"))
        .outerjoin(
            AnalyticsChange,
            (col(AnalyticsChange.subject_id) == table.key)
            & (col(AnalyticsChange.fact_kind) == table.kind),
        )
        .order_by(table.key)
        .execution_options(yield_per=4096)
    )


def analytics_table(table: FactTable) -> str:
    return f"analytics_{table.kind.value}"
