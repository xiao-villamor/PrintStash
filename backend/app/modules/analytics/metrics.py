"""Portable analytical expressions compiled for the native connections."""

from functools import lru_cache
from typing import Any

from app.modules.analytics.layout import PRINT_FACT, Dialect, logical_schema


@lru_cache(maxsize=2)
def monthly_print_query(dialect: Dialect) -> str:
    import ibis

    @ibis.udf.agg.builtin(name="fsum")
    def compensated_sum(value: float) -> float: ...

    @ibis.udf.scalar.builtin(
        name="round_even" if dialect is Dialect.DUCKDB else "roundBankers"
    )
    def round_half_even(value: float, digits: int) -> float: ...

    table_name = "print_job" if dialect is Dialect.DUCKDB else "live_print_job"
    source = ibis.table(logical_schema(PRINT_FACT), name=table_name)
    # Ibis exposes column types dynamically for tables built from a runtime schema.
    facts: Any = source.filter(source.state.notnull())
    completed = facts.state == "completed"

    def total(column, digits):
        has_value = completed & column.notnull()
        if dialect is Dialect.DUCKDB:
            summed = compensated_sum(completed.ifelse(column, None))
        else:
            summed = column.sum(where=completed)
        return (facts.count(where=has_value) > 0).ifelse(
            round_half_even(summed, digits), None
        )

    query = facts.group_by(
        facts.occurred_at.truncate("month").date().name("month"),
        facts.printer_id,
        facts.printer_name,
    ).aggregate(
        completed=facts.count(where=completed),
        failed=facts.count(where=facts.state == "failed"),
        cancelled=facts.count(where=facts.state == "cancelled"),
        filament_g=total(facts.filament_g, 2),
        total_cost=total(facts.cost, 4),
        known_filament=facts.count(where=completed & facts.filament_g.notnull()),
        known_cost=facts.count(where=completed & facts.cost.notnull()),
    )
    return ibis.to_sql(
        query.order_by(query.month, query.printer_id.asc(nulls_first=False)),
        dialect=dialect,
    )
