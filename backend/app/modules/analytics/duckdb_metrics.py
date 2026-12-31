"""DuckDB adapter for the Statistics metric reader."""

from collections.abc import Generator, Iterable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import duckdb
import numpy as np

from app.modules.analytics.duckdb_projection import connect
from app.modules.analytics.duckdb_state_intervals import (
    StateIntervalRange,
    first_observation,
    read_utilization,
)
from app.modules.analytics.layout import id_list
from app.modules.analytics.metric_catalog import (
    METRICS,
    CalendarGrain,
    MetricDefinition,
    MetricFilter,
    MetricKind,
    MetricRanking,
    MetricSource,
    SortDirection,
)
from app.modules.analytics.metric_reads import (
    AllFacts,
    Calendar,
    Measurement,
    MeasureOrder,
    MetricFilters,
    MetricRequest,
    MetricRow,
    MetricScope,
    MetricStoreUnavailable,
    RankedRows,
    RankedSubjects,
    RankingTotals,
    Rate,
    SettledCollections,
    VisibleArtifacts,
    VisiblePrinters,
    VisiblePrints,
)

if TYPE_CHECKING:
    from duckdb import DuckDBPyConnection

_TOTALS = 3


@dataclass(frozen=True)
class Measure:
    name: str
    aggregate: str
    sample: str
    predicate: str = "TRUE"


@dataclass(frozen=True)
class Ratio:
    name: str
    numerator: str
    denominator: str
    sample: str
    predicate: str = "TRUE"


_COMPLETE = "state = 'completed'"
_FAILED = "state = 'failed'"
_DECIDED = "state IN ('completed', 'failed')"
_CANCELLED = "state = 'cancelled'"
_FILAMENT = Measure(
    "filament_kg", "fsum(filament_g){where} / 1000", "filament_g", _COMPLETE
)
_COST = Measure("total_cost", "round_even(fsum(cost){where}, 4)", "cost", _COMPLETE)
_HOURS = Measure(
    "print_hours",
    "sum(coalesce(observed_seconds, estimated_time_s)){where} / 3600",
    "coalesce(observed_seconds, estimated_time_s)",
    _COMPLETE,
)
_OUTCOMES = (
    Measure("completed", "count(*){where}", "*", _COMPLETE),
    Measure("failed", "count(*){where}", "*", _FAILED),
    Measure("cancelled", "count(*){where}", "*", _CANCELLED),
)
_DURATION_PAIR = f"{_COMPLETE} AND actual_duration_s >= 0 AND estimated_time_s > 0"
_FILAMENT_PAIR = f"{_COMPLETE} AND filament_used_g >= 0 AND filament_weight_g > 0"
_RETRIES = "greatest(dispatch_attempts - 1, 0)"


@dataclass(frozen=True)
class _MetricSQL:
    outputs: tuple[Measure | Ratio, ...]
    order_by: str | None
    population: str


def _metric(
    *outputs: Measure | Ratio,
    order_by: str | None = None,
    population: str = "TRUE",
) -> _MetricSQL:
    return _MetricSQL(outputs, order_by, population)


_SQL = {
    MetricKind.MONTHLY_PRINTER_TOTALS: _metric(
        *_OUTCOMES,
        Measure(
            "filament_g",
            "round_even(fsum(filament_g){where}, 2)",
            "filament_g",
            _COMPLETE,
        ),
        _COST,
    ),
    MetricKind.PRINT_OUTCOMES: _metric(*_OUTCOMES),
    MetricKind.FAILURES_BY_CATEGORY: _metric(
        Measure("failed", "count(*)", "*"), population=_FAILED
    ),
    MetricKind.FAILURES_BY_PRINTER: _metric(
        Measure("failed", "count(*)", "*"), population=_FAILED
    ),
    MetricKind.SUCCESS_RATE: _metric(
        Ratio(
            "success_rate",
            "coalesce(count_if(state = 'completed'){where}, 0)",
            "count(*){where}",
            "*",
            _DECIDED,
        )
    ),
    MetricKind.PRINT_HOURS: _metric(_HOURS),
    MetricKind.PRINT_FILAMENT_KG: _metric(_FILAMENT),
    MetricKind.PRINT_COST: _metric(_COST),
    MetricKind.COST_PER_COMPLETED_PRINT: _metric(
        Ratio(
            "cost_per_print",
            "fsum(cost){where}",
            "count(*){where}",
            "*",
            f"{_COMPLETE} AND cost IS NOT NULL",
        )
    ),
    MetricKind.FAILED_WASTE: _metric(
        Measure(
            "measured_grams", "fsum(filament_used_g){where}", "filament_used_g", _FAILED
        ),
        Measure(
            "estimated_grams",
            "fsum(filament_weight_g * progress){where}",
            "filament_weight_g",
            f"{_FAILED} AND filament_used_g IS NULL AND progress > 0 AND progress <= 1",
        ),
        Measure(
            "recorded_cost",
            "fsum(waste_cost){where}",
            "waste_cost",
            f"{_FAILED} AND NOT waste_cost_estimated",
        ),
        Measure(
            "estimated_cost",
            "fsum(waste_cost){where}",
            "waste_cost",
            f"{_FAILED} AND waste_cost_estimated",
        ),
        population=_FAILED,
    ),
    MetricKind.DURATION_ACCURACY: _metric(
        Measure(
            "p50",
            "quantile_cont(actual_duration_s / estimated_time_s, 0.5){where}",
            "*",
            _DURATION_PAIR,
        ),
        Measure(
            "p90",
            "quantile_cont(actual_duration_s / estimated_time_s, 0.9){where}",
            "*",
            _DURATION_PAIR,
        ),
    ),
    MetricKind.FILAMENT_ACCURACY: _metric(
        Ratio(
            "actual_to_estimated",
            "fsum(filament_used_g){where}",
            "fsum(filament_weight_g){where}",
            "*",
            _FILAMENT_PAIR,
        )
    ),
    MetricKind.QUEUE_WAIT: _metric(
        Measure(
            "p50_seconds",
            "quantile_cont(epoch(started_at - created_at), 0.5){where}",
            "*",
            "started_at >= created_at",
        ),
        Measure(
            "p95_seconds",
            "quantile_cont(epoch(started_at - created_at), 0.95){where}",
            "*",
            "started_at >= created_at",
        ),
    ),
    MetricKind.DISPATCH_RETRIES: _metric(
        Measure("retries", f"sum({_RETRIES}){{where}}", "*")
    ),
    MetricKind.BETWEEN_FAILURES: _metric(
        Measure("mean_prints", "avg(interval_prints)", "interval_prints"),
        Measure("mean_hours", "avg(interval_seconds) / 3600", "interval_seconds"),
    ),
    MetricKind.SINCE_MAINTENANCE: _metric(
        Measure("elapsed_hours", "max(elapsed_hours)", "DISTINCT elapsed_hours"),
        Measure(
            "print_hours",
            "CASE WHEN count(print_id) = 0 THEN 0 ELSE sum(print_seconds) / 3600 END",
            "print_seconds",
        ),
    ),
    MetricKind.TOP_MODELS: _metric(
        Measure("completed", "max(completed){where}", "*", "completed > 0"),
        order_by="completed DESC",
        population="completed > 0",
    ),
    MetricKind.REPRINT_RATE: _metric(
        Ratio(
            "reprint_rate",
            "coalesce(count_if(completed > 1){where}, 0)",
            "count(*){where}",
            "*",
            "completed > 0",
        )
    ),
    MetricKind.UNPRINTED_MODELS: _metric(
        Measure("completed", "max(completed)", "*"), population="completed = 0"
    ),
    MetricKind.PRINTED_REVISIONS: _metric(
        Measure(
            "revisions",
            "count(DISTINCT gcode_revision_id){where}",
            "*",
            f"{_COMPLETE} AND gcode_revision_id IS NOT NULL",
        ),
        population=f"{_COMPLETE} AND gcode_revision_id IS NOT NULL",
    ),
    MetricKind.COLLECTION_TOTALS: _metric(*_OUTCOMES, _HOURS, _FILAMENT, _COST),
    MetricKind.LIBRARY_GROWTH: _metric(
        Measure("artifacts", "count(*){where}", "*"),
        Measure("bytes", "sum(size_bytes)", "size_bytes"),
    ),
    MetricKind.MATERIAL_CONSUMPTION: _metric(_FILAMENT),
    MetricKind.EFFECTIVE_COST_PER_KG: _metric(
        Ratio(
            "cost_per_kg",
            "fsum(cost){where}",
            "fsum(filament_g){where} / 1000",
            "*",
            f"{_COMPLETE} AND filament_g > 0 AND cost IS NOT NULL",
        )
    ),
    MetricKind.SPOOL_CONSUMPTION: _metric(
        Measure(
            "filament_kg",
            "fsum(filament_used_g){where} / 1000",
            "filament_used_g",
            f"{_COMPLETE} AND spool_id IS NOT NULL",
        ),
        population="spool_id IS NOT NULL",
    ),
    MetricKind.THERMAL_STABILITY: _metric(
        Measure("stddev_c", "stddev_pop(temperature_c)", "temperature_c")
    ),
    MetricKind.THERMAL_DEVIATION: _metric(
        Measure("mean_deviation_c", "avg(deviation_c)", "deviation_c")
    ),
    MetricKind.HEATUP_TIME: _metric(
        Measure("mean_seconds", "avg(heatup_seconds)", "heatup_seconds")
    ),
}


@dataclass(frozen=True)
class _Source:
    sql: str
    time: str = "occurred_at"


_FILTER_FIELDS = {
    MetricFilter.PRINTER: "printer_id",
    MetricFilter.COLLECTION: "collection_id",
    MetricFilter.MATERIAL: "material_type",
    MetricFilter.MODEL: "model_id",
    MetricFilter.SPOOL_FILAMENT: "spool_filament_id",
    MetricFilter.SLICER: "slicer_name",
}


def _utc(value: datetime) -> datetime:
    # The projection and ledger store UTC as a timezone-free TIMESTAMP.
    return value.astimezone(UTC).replace(tzinfo=None)


def _period(column: str, filters: MetricFilters, bindings: dict) -> list[str]:
    clauses = []
    if filters.start_at is not None:
        bindings["start_at"] = _utc(filters.start_at)
        clauses.append(f"{column} >= $start_at")
    if filters.end_at is not None:
        bindings["end_at"] = _utc(filters.end_at)
        clauses.append(f"{column} < $end_at")
    return clauses


def _where(clauses: list[str]) -> str:
    return " AND ".join(clauses) if clauses else "TRUE"


def _ids(values) -> np.ndarray:
    return np.fromiter(values, dtype=np.int64)


def _bind_scope(
    engine: "DuckDBPyConnection",
    scope: AllFacts | VisibleArtifacts | VisiblePrints | SettledCollections,
    *,
    artifacts: bool,
) -> tuple[str, str]:
    """Register the caller's visible rows on this read's own cursor.

    A Python list parameter is converted element by element, which took about
    ten seconds per 100,000 ids; NumPy columns are scanned in place. The
    registration lives and dies with the cursor, so concurrent reads never
    share a scope.
    """
    if isinstance(scope, AllFacts):
        return "", "TRUE"
    if isinstance(scope, SettledCollections):
        engine.register("scope_collections", {"id": _ids(scope.collection_ids)})
        model_scope = """
            JOIN (SELECT id AS collection_id FROM scope_collections) scope
                ON scope.collection_id = m.collection_id
        """
        if artifacts:
            # Artifacts join the scoped models directly.
            return model_scope, "TRUE"
        # Print facts only left-join their Model, so restrict them explicitly.
        visible = "p.model_id IN (SELECT id FROM models)"
        if scope.printer_ids is None:
            return model_scope, visible
        engine.register("scope_printers", {"id": _ids(scope.printer_ids)})
        return (
            model_scope,
            f"{visible} AND p.printer_id IN (SELECT id FROM scope_printers)",
        )
    engine.register(
        "scope_models",
        {
            "id": _ids(row.id for row in scope.models),
            # NumPy integers have no null; the mask below restores it.
            "collection_id": _ids(
                0 if row.collection_id is None else row.collection_id
                for row in scope.models
            ),
            "has_collection": np.fromiter(
                (row.collection_id is not None for row in scope.models), dtype=bool
            ),
        },
    )
    model_scope = """
        JOIN (
            SELECT id, CASE WHEN has_collection THEN collection_id END AS collection_id
            FROM scope_models
        ) scope ON scope.id = m.id
    """
    if isinstance(scope, VisibleArtifacts):
        engine.register("scope_artifacts", {"id": _ids(scope.ids)})
        return model_scope, "a.id IN (SELECT id FROM scope_artifacts)"
    engine.register(
        "scope_jobs",
        {
            "id": _ids(row.id for row in scope.jobs),
            "model_id": _ids(row.model_id for row in scope.jobs),
            "file_id": _ids(row.file_id for row in scope.jobs),
            "printer_id": _ids(
                0 if row.printer_id is None else row.printer_id for row in scope.jobs
            ),
            "has_printer": np.fromiter(
                (row.printer_id is not None for row in scope.jobs), dtype=bool
            ),
        },
    )
    return (
        model_scope,
        """
        EXISTS (
            SELECT 1 FROM scope_jobs visible
            WHERE visible.id = p.id AND visible.model_id = p.model_id
                AND visible.file_id = p.file_id
                AND CASE WHEN visible.has_printer THEN visible.printer_id END
                    IS NOT DISTINCT FROM p.printer_id
        )
    """,
    )


# The SQL form of ``DashboardPrint.observed_duration_s``.
_OBSERVED_SECONDS = """
    coalesce(p.actual_duration_s, CASE
        WHEN p.state = 'completed' AND p.finished_at > p.started_at
        THEN floor(epoch(p.finished_at - p.started_at))::BIGINT
    END)
"""


def _print_inputs(
    definition: MetricDefinition,
    filters: MetricFilters,
    bindings: dict,
    predicates: dict[MetricFilter, str],
    scope: str,
) -> str:
    terms = [scope, *predicates.values()]
    if definition.source is not MetricSource.THERMAL_SAMPLES:
        terms.extend(_period("p.occurred_at", filters, bindings))
    return f"""
        SELECT p.*, m.collection_id,
            {_OBSERVED_SECONDS} AS observed_seconds,
            coalesce(p.cost, p.production_material_cost, round_even(
                coalesce(p.filament_used_g,
                    CASE WHEN p.progress > 0 AND p.progress <= 1
                         THEN p.filament_weight_g * p.progress END
                ) * p.production_material_per_kg / 1000, 4
            )) AS waste_cost,
            CASE WHEN p.cost IS NULL
                THEN coalesce(p.production_currency, p.production_rate_currency)
            END AS waste_currency,
            p.cost IS NULL AND (
                p.filament_used_g IS NULL OR
                (p.production_material_cost IS NOT NULL
                    AND p.production_cost_estimated IS DISTINCT FROM FALSE)
            ) AS waste_cost_estimated
        FROM print_job p LEFT JOIN models m ON m.id = p.model_id
        WHERE p.state IS NOT NULL AND ({_where(terms)})
    """


_FAILURE_INTERVALS = """
    SELECT printer_id, prints - lag(prints) OVER failures AS interval_prints,
        CASE WHEN unknown = lag(unknown) OVER failures
             THEN seconds - lag(seconds) OVER failures END AS interval_seconds
    FROM (
        SELECT printer_id, id, occurred_at, state,
            count_if(state = 'completed') OVER timeline AS prints,
            count_if(state = 'completed' AND observed_seconds IS NULL) OVER timeline AS unknown,
            sum(CASE WHEN state = 'completed' THEN coalesce(observed_seconds, 0)
                     ELSE 0 END) OVER timeline AS seconds
        FROM jobs
        WHERE printer_id IS NOT NULL AND state IN ('completed', 'failed')
        WINDOW timeline AS (
            PARTITION BY printer_id ORDER BY occurred_at, id ROWS UNBOUNDED PRECEDING
        )
    )
    WHERE state = 'failed'
    WINDOW failures AS (PARTITION BY printer_id ORDER BY occurred_at, id)
    QUALIFY interval_prints IS NOT NULL
"""


def _source(
    definition: MetricDefinition,
    filters: MetricFilters,
    bindings: dict,
    predicates: dict[MetricFilter, str],
    scope: str,
) -> _Source:
    match definition.source:
        case MetricSource.PRINT_JOB:
            return _Source("SELECT * FROM jobs")
        case MetricSource.DISPATCH:
            terms = [
                scope,
                *predicates.values(),
                *_period("p.dispatch_ended_at", filters, bindings),
            ]
            return _Source(
                f"""
                SELECT p.printer_id, p.dispatch_attempts, p.dispatch_ended_at
                FROM print_job p LEFT JOIN models m ON m.id = p.model_id
                WHERE p.dispatch_ended_at IS NOT NULL AND ({_where(terms)})
            """,
                "dispatch_ended_at",
            )
        case MetricSource.MODEL_PRINT_COUNTS:
            model_filters = _where(
                [
                    clause
                    for clause in (
                        "m.id = $model_id" if filters.model_id is not None else None,
                        predicates.get(MetricFilter.COLLECTION),
                    )
                    if clause is not None
                ]
            )
            return _Source(f"""
                SELECT m.id AS model_id, count(p.id) AS completed
                FROM models m LEFT JOIN jobs p ON m.id = p.model_id AND p.state = 'completed'
                WHERE {model_filters}
                GROUP BY m.id
            """)
        case MetricSource.ARTIFACT:
            terms = [
                scope,
                *predicates.values(),
                *_period("a.uploaded_at", filters, bindings),
            ]
            return _Source(
                f"""
                SELECT a.* FROM analytics_artifact a JOIN models m ON m.id = a.model_id
                WHERE a.present AND ({_where(terms)})
            """,
                "uploaded_at",
            )
        case MetricSource.FAILURE_INTERVAL:
            return _Source(_FAILURE_INTERVALS)
        case MetricSource.MAINTENANCE:
            printer = (
                "TRUE" if filters.printer_id is None else "e.printer_id = $printer_id"
            )
            event_period = _where(_period("e.performed_at", filters, bindings))
            return _Source(f"""
                WITH last_events AS (
                    SELECT e.printer_id, e.category, max(e.performed_at) AS performed_at
                    FROM analytics_maintenance_event e JOIN analytics_printer p ON p.id = e.printer_id
                    WHERE e.present AND p.present AND ({event_period}) AND ({printer})
                    GROUP BY e.printer_id, e.category
                )
                SELECT event.printer_id, event.category,
                    epoch($end_at::TIMESTAMP - event.performed_at) / 3600 AS elapsed_hours,
                    j.id AS print_id, j.observed_seconds AS print_seconds
                FROM last_events event LEFT JOIN jobs j
                    ON event.printer_id = j.printer_id
                    AND j.state = 'completed' AND j.occurred_at >= event.performed_at
            """)
        case MetricSource.THERMAL_SAMPLES:
            period = _where(_period("t.sampled_at", filters, bindings))
            return _Source(f"""
                SELECT p.printer_id, p.material_type, sensor, temperature_c
                FROM printer_telemetry t JOIN jobs p
                    ON p.id = t.print_job_id AND p.printer_id = t.printer_id
                CROSS JOIN LATERAL (VALUES
                    ('nozzle', t.nozzle_c), ('bed', t.bed_c), ('chamber', t.chamber_c)
                ) reading(sensor, temperature_c)
                WHERE t.state != 'offline' AND temperature_c IS NOT NULL AND ({period})
            """)
        case MetricSource.THERMAL_SUMMARY:
            return _Source("""
                SELECT p.printer_id, p.material_type, p.occurred_at, sensor,
                    deviation_c, heatup_seconds
                FROM analytics_print_telemetry_summary s JOIN jobs p ON p.id = s.id
                CROSS JOIN LATERAL (VALUES
                    ('nozzle', s.nozzle_mean_deviation_c, s.nozzle_heatup_seconds),
                    ('bed', s.bed_mean_deviation_c, s.bed_heatup_seconds)
                ) reading(sensor, deviation_c, heatup_seconds)
                WHERE s.present
            """)
        case MetricSource.PRINTER_STATE_INTERVAL:
            # _read sends utilization to read_utilization before building SQL
            # facts, so reaching here is a routing bug, not a request error.
            raise RuntimeError("Printer state intervals have no SQL fact source")


def _bucket(calendar: Calendar, time_column: str, bindings: dict) -> str:
    local = time_column
    if calendar.timezone != "UTC":
        bindings["timezone"] = calendar.timezone
        local = f"timezone($timezone, timezone('UTC', {time_column}))"
    if calendar.grain is CalendarGrain.WEEK:
        shift = f"INTERVAL '{int(calendar.week_start)} days'"
        return f"(date_trunc('week', {local} - {shift}) + {shift})::DATE"
    return f"date_trunc('{calendar.grain.value}', {local})::DATE"


def _calendar_facts(
    calendar: Calendar, time_column: str, source_sql: str, bindings: dict
) -> list[str]:
    """Label each fact with its local calendar bucket.

    Converting every fact to local time dominated a year of daily series, so
    outside UTC only the bucket boundaries are converted, one per bucket, and
    each fact takes the last boundary at or before its UTC time.
    """
    if calendar.timezone == "UTC":
        bucket = _bucket(calendar, time_column, bindings)
        return [f"facts AS (SELECT *, {bucket} AS bucket FROM ({source_sql}))"]
    first = _bucket(calendar, "span.first_at", bindings)
    last = _bucket(calendar, "span.last_at", bindings)
    unit = "WEEK" if calendar.grain is CalendarGrain.WEEK else calendar.grain.name
    step = f"INTERVAL 1 {unit}"
    return [
        f"source_rows AS ({source_sql})",
        f"""span AS (
            SELECT min({time_column}) AS first_at, max({time_column}) AS last_at
            FROM source_rows
        )""",
        # A repeated local midnight converts to its later occurrence, so keep
        # the earliest nearby instant whose local time already reaches it.
        f"""calendar_candidates AS (
            SELECT local,
                timezone('UTC', timezone($timezone, local))::TIMESTAMP - shift
                    AS starts_at
            FROM span,
                range({first}::TIMESTAMP, {last}::TIMESTAMP + {step}, {step})
                    AS steps(local),
                (VALUES (INTERVAL 0 MINUTE), (INTERVAL 30 MINUTE),
                    (INTERVAL 1 HOUR), (INTERVAL 2 HOUR)) AS shifts(shift)
            WHERE span.first_at IS NOT NULL
        )""",
        """calendar_buckets AS (
            SELECT local::DATE AS bucket, min(starts_at) AS starts_at
            FROM calendar_candidates
            WHERE timezone($timezone, timezone('UTC', starts_at))::TIMESTAMP >= local
            GROUP BY local
        )""",
        f"""facts AS (
            SELECT source_rows.*, calendar_buckets.bucket
            FROM source_rows ASOF LEFT JOIN calendar_buckets
                ON source_rows.{time_column} >= calendar_buckets.starts_at
        )""",
    ]


def _outputs(sql: _MetricSQL) -> list[str]:
    columns = ["count(*) AS n"]
    for output in sql.outputs:
        where = (
            f" FILTER (WHERE {output.predicate})" if output.predicate != "TRUE" else ""
        )
        if isinstance(output, Ratio):
            columns.extend(
                [
                    f"coalesce({output.numerator.format(where=where)}, 0)",
                    f"coalesce({output.denominator.format(where=where)}, 0)",
                ]
            )
        else:
            columns.append(f"{output.aggregate.format(where=where)} AS {output.name}")
        columns.append(f"count({output.sample}){where} AS {output.name}_samples")
    return columns


class DuckDBMetricReader:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _engine(self) -> "Generator[DuckDBPyConnection]":
        try:
            with connect(self.path) as engine:
                yield engine
        except (duckdb.IOException, duckdb.ConnectionException) as exc:
            raise MetricStoreUnavailable(
                "The DuckDB projection is unavailable"
            ) from exc

    def read(self, request: MetricRequest, scope: MetricScope) -> list[MetricRow]:
        with self._engine() as engine:
            return _read(engine, request, scope)

    def read_first(
        self, request: MetricRequest, scope: MetricScope, order: MeasureOrder
    ) -> RankedRows:
        with self._engine() as engine:
            return _read_first(engine, request, scope, order)

    def read_subjects(
        self, request: MetricRequest, scope: MetricScope
    ) -> RankedSubjects:
        with self._engine() as engine:
            return _read_subjects(engine, request, scope)

    def read_only(
        self, request: MetricRequest, scope: MetricScope, ids: Sequence[int | None]
    ) -> list[MetricRow]:
        with self._engine() as engine:
            return _read_only(engine, request, scope, ids)


def _read_utilization(
    engine: "DuckDBPyConnection", filters: MetricFilters, scope: VisiblePrinters
) -> list[MetricRow]:
    if filters.end_at is None:
        raise ValueError("Printer utilization requires a period end")
    start_at = filters.start_at
    if start_at is None:
        start_at = first_observation(engine, scope.ids)
        if start_at is None or start_at >= filters.end_at:
            return []
    rows = read_utilization(
        engine, scope.ids, StateIntervalRange(start_at, filters.end_at)
    )
    return [
        MetricRow(
            keys={"printer_id": row.printer_id},
            n=row.observed_intervals,
            values={
                "utilization": Rate(
                    row.printing_us / 1_000_000,
                    row.available_us / 1_000_000,
                    row.available_intervals,
                ),
                "offline_seconds": Measurement(
                    row.offline_us / 1_000_000, row.offline_intervals
                ),
                "maintenance_seconds": Measurement(
                    row.maintenance_us / 1_000_000, row.maintenance_intervals
                ),
                "unknown_seconds": Measurement(
                    row.unknown_us / 1_000_000, row.unknown_intervals
                ),
            },
        )
        for row in rows
    ]


@dataclass(frozen=True)
class _Groups:
    """One metric's grouped result as SQL, before any row is fetched."""

    ctes: list[str]
    select: str
    order: str
    keys: list[str]
    outputs: tuple[Measure | Ratio, ...]
    bindings: dict


def _grouped(
    engine: "DuckDBPyConnection", request: MetricRequest, scope: MetricScope
) -> _Groups | None:
    """Compile the grouped result, or None when its source holds no facts yet."""
    definition = METRICS[request.kind]
    if isinstance(scope, VisiblePrinters):
        raise ValueError("Printer scope is only supported for utilization")
    sql = _SQL[request.kind]
    filters = request.filters
    calendar = request.calendar
    bindings = {}
    predicates = {}
    for key, column in _FILTER_FIELDS.items():
        value = getattr(filters, column)
        if value is not None:
            bindings[column] = value
            qualifier = "m" if key is MetricFilter.COLLECTION else "p"
            if definition.source is MetricSource.ARTIFACT and key is MetricFilter.MODEL:
                qualifier, column = "m", "id"
            predicates[key] = f"{qualifier}.{column} = ${key.value}"
    model_join, fact_scope = _bind_scope(
        engine, scope, artifacts=definition.source is MetricSource.ARTIFACT
    )
    if (
        definition.source is MetricSource.THERMAL_SAMPLES
        and engine.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = 'main' AND table_name = 'printer_telemetry'"
        ).fetchall()[0][0]
        == 0
    ):
        return None
    collection = "scope.collection_id" if model_join else "m.collection_id"
    ctes = [
        f"""
        models AS (
            SELECT m.id, {collection} AS collection_id
            FROM analytics_model m {model_join} WHERE m.present
        )
    """
    ]
    if definition.source is not MetricSource.ARTIFACT:
        jobs = _print_inputs(definition, filters, bindings, predicates, fact_scope)
        ctes.append(f"jobs AS ({jobs})")
    source = _source(definition, filters, bindings, predicates, fact_scope)
    keys = list(definition.keys)
    if calendar is not None:
        ctes.extend(_calendar_facts(calendar, source.time, source.sql, bindings))
        keys.insert(0, "bucket")
    else:
        ctes.append(f"facts AS ({source.sql})")
    select = ", ".join([*keys, *_outputs(sql)])
    grouping = f"GROUP BY {', '.join(keys)}" if keys else ""
    sort_keys = [f"{key} NULLS LAST" for key in keys]
    if sql.order_by is not None:
        sort_keys.insert(0, sql.order_by)
    order = f"ORDER BY {', '.join(sort_keys)}" if sort_keys else ""
    return _Groups(
        ctes,
        f"SELECT {select} FROM facts WHERE {sql.population} {grouping}",
        order,
        keys,
        sql.outputs,
        bindings,
    )


def _rows(groups: _Groups, data: Iterable[tuple]) -> list[MetricRow]:
    rows = []
    for row in data:
        keys_and_values = iter(row)
        labels = {key: next(keys_and_values) for key in groups.keys}
        n = next(keys_and_values)
        values: dict[str, Measurement | Rate] = {}
        for output in groups.outputs:
            if isinstance(output, Ratio):
                values[output.name] = Rate(
                    next(keys_and_values), next(keys_and_values), next(keys_and_values)
                )
            else:
                values[output.name] = Measurement(
                    next(keys_and_values), next(keys_and_values)
                )
        rows.append(MetricRow(labels, n, values))
    return rows


def _read(
    engine: "DuckDBPyConnection", request: MetricRequest, scope: MetricScope
) -> list[MetricRow]:
    if METRICS[request.kind].source is MetricSource.PRINTER_STATE_INTERVAL:
        if not isinstance(scope, VisiblePrinters):
            raise ValueError("Printer utilization requires a live printer scope")
        return _read_utilization(engine, request.filters, scope)
    groups = _grouped(engine, request, scope)
    if groups is None:
        return []
    data = engine.execute(
        f"WITH {', '.join(groups.ctes)} {groups.select} {groups.order}",
        groups.bindings,
    ).fetchall()
    return _rows(groups, data)


@dataclass(frozen=True)
class _Ranked:
    """The groups a ranking counts, as a query whose rows stay in the store."""

    groups: _Groups
    ranking: MetricRanking
    query: str

    @property
    def totals(self) -> str:
        measure = self.ranking.measure
        if measure is None:
            return "count(*){over}, NULL, NULL"
        return (
            f"count(*){{over}}, coalesce(sum({measure}){{over}}, 0), "
            f"coalesce(max({measure}){{over}}, 0)"
        )


def _ranked(
    engine: "DuckDBPyConnection", request: MetricRequest, scope: MetricScope
) -> _Ranked:
    ranking = METRICS[request.kind].ranking
    groups = _grouped(engine, request, scope)
    if ranking is None or groups is None:
        raise ValueError(f"{request.kind} has no ranking")
    counted = "TRUE" if ranking.measure is None else f"{ranking.measure} > 0"
    ctes = [
        *groups.ctes,
        f"grouped AS ({groups.select})",
        f"ranked AS (SELECT * FROM grouped WHERE {counted})",
    ]
    return _Ranked(groups, ranking, f"WITH {', '.join(ctes)}")


def _read_first(
    engine: "DuckDBPyConnection",
    request: MetricRequest,
    scope: MetricScope,
    order: MeasureOrder,
) -> RankedRows:
    ranked = _ranked(engine, request, scope)
    direction = "ASC" if order.direction is SortDirection.ASCENDING else "DESC"
    catalog_order = ranked.groups.order.removeprefix("ORDER BY ")
    data = engine.execute(
        f"{ranked.query} SELECT *, {ranked.totals.format(over=' OVER ()')} FROM ranked "
        f"ORDER BY {order.measure} {direction} NULLS LAST, {catalog_order} "
        "LIMIT $limit",
        {**ranked.groups.bindings, "limit": order.limit},
    ).fetchall()
    if not data:
        empty = None if ranked.ranking.measure is None else 0
        return RankedRows([], RankingTotals(0, empty, empty))
    return RankedRows(
        _rows(ranked.groups, (row[:-_TOTALS] for row in data)),
        RankingTotals(*data[0][-_TOTALS:]),
    )


def _read_subjects(
    engine: "DuckDBPyConnection", request: MetricRequest, scope: MetricScope
) -> RankedSubjects:
    ranked = _ranked(engine, request, scope)
    [(ids, groups, total, largest)] = engine.execute(
        f"{ranked.query} SELECT list({ranked.ranking.subject} {ranked.groups.order}), "
        f"{ranked.totals.format(over='')} FROM ranked",
        ranked.groups.bindings,
    ).fetchall()
    return RankedSubjects(ids or [], RankingTotals(groups, total, largest))


def _read_only(
    engine: "DuckDBPyConnection",
    request: MetricRequest,
    scope: MetricScope,
    ids: Sequence[int | None],
) -> list[MetricRow]:
    ranked = _ranked(engine, request, scope)
    subject = ranked.ranking.subject
    chosen = f"{subject} IN (SELECT unnest(CAST($chosen::JSON AS BIGINT[])))"
    if None in ids:
        chosen = f"({chosen} OR {subject} IS NULL)"
    data = engine.execute(
        f"{ranked.query} SELECT * FROM ranked WHERE {chosen} {ranked.groups.order}",
        {
            **ranked.groups.bindings,
            "chosen": id_list(id for id in ids if id is not None),
        },
    ).fetchall()
    return _rows(ranked.groups, data)
