"""Definitions for the Statistics catalog.

Period filters select UTC instants in [start, end). Calendar buckets label the
local date of their first day. The catalog exposes eligible observations per
measure so a missing value cannot be confused with a recorded zero.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType


class MetricKind(StrEnum):
    MONTHLY_PRINTER_TOTALS = "monthly_printer_totals"
    PRINT_OUTCOMES = "print_outcomes"
    SUCCESS_RATE = "success_rate"
    FAILURES_BY_CATEGORY = "failures_by_category"
    FAILURES_BY_PRINTER = "failures_by_printer"
    PRINT_HOURS = "print_hours"
    PRINT_FILAMENT_KG = "print_filament_kg"
    PRINT_COST = "print_cost"
    COST_PER_COMPLETED_PRINT = "cost_per_completed_print"
    FAILED_WASTE = "failed_waste"
    DURATION_ACCURACY = "duration_accuracy"
    FILAMENT_ACCURACY = "filament_accuracy"
    QUEUE_WAIT = "queue_wait"
    DISPATCH_RETRIES = "dispatch_retries"
    BETWEEN_FAILURES = "between_failures"
    PRINTER_UTILIZATION = "printer_utilization"
    SINCE_MAINTENANCE = "since_maintenance"
    TOP_MODELS = "top_models"
    REPRINT_RATE = "reprint_rate"
    UNPRINTED_MODELS = "unprinted_models"
    PRINTED_REVISIONS = "printed_revisions"
    COLLECTION_TOTALS = "collection_totals"
    LIBRARY_GROWTH = "library_growth"
    MATERIAL_CONSUMPTION = "material_consumption"
    EFFECTIVE_COST_PER_KG = "effective_cost_per_kg"
    SPOOL_CONSUMPTION = "spool_consumption"
    THERMAL_STABILITY = "thermal_stability"
    THERMAL_DEVIATION = "thermal_deviation"
    HEATUP_TIME = "heatup_time"


class MetricShape(StrEnum):
    SCALAR = "scalar"
    BREAKDOWN = "breakdown"
    CALENDAR = "calendar"


class MetricSource(StrEnum):
    PRINT_JOB = "print_job"
    MODEL_PRINT_COUNTS = "model_print_counts"
    ARTIFACT = "artifact"
    DISPATCH = "dispatch"
    FAILURE_INTERVAL = "failure_interval"
    MAINTENANCE = "maintenance"
    PRINTER_STATE_INTERVAL = "printer_state_interval"
    THERMAL_SAMPLES = "thermal_samples"
    THERMAL_SUMMARY = "thermal_summary"


class MetricFilter(StrEnum):
    PERIOD = "period"
    PRINTER = "printer_id"
    COLLECTION = "collection_id"
    MATERIAL = "material_type"
    MODEL = "model_id"
    SPOOL_FILAMENT = "spool_filament_id"
    SLICER = "slicer_name"


class QueryClass(StrEnum):
    INTERACTIVE = "interactive"
    BATCH = "batch"


class MetricPermission(StrEnum):
    COLLECTION_VIEW = "collection_view"
    SUPERUSER = "superuser"
    PRINTER_VIEW = "printer_view"
    COLLECTION_AND_PRINTER_VIEW = "collection_and_printer_view"


class CalendarGrain(StrEnum):
    DAY = "day"
    WEEK = "week"
    MONTH = "month"


class SortDirection(StrEnum):
    ASCENDING = "asc"
    DESCENDING = "desc"


class RankingSort(StrEnum):
    """What a ranking orders its groups by: their name or one of its measures."""

    NAME = "name"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PRINT_HOURS = "print_hours"
    FILAMENT_KG = "filament_kg"
    TOTAL_COST = "total_cost"
    REVISIONS = "revisions"


class RankedSubject(StrEnum):
    MODEL = "model_id"
    COLLECTION = "collection_id"


class MetricValueKind(StrEnum):
    MEASUREMENT = "measurement"
    RATE = "rate"


@dataclass(frozen=True)
class MetricRanking:
    """A metric with one group per Model or collection, so its size follows the library.

    A group counts once its *measure* is above zero. Without a measure every
    group counts, and only names can order them.
    """

    subject: RankedSubject
    measure: RankingSort | None


@dataclass(frozen=True)
class MetricDefinition:
    shape: MetricShape
    source: MetricSource
    query_class: QueryClass
    filters: frozenset[MetricFilter]
    permission: MetricPermission
    keys: tuple[str, ...]
    outputs: Mapping[str, MetricValueKind]
    default_grain: CalendarGrain | None = None
    ranking: MetricRanking | None = None


# These measures keep their scalar default and also support a calendar query.
CALENDAR_SCALARS = frozenset(
    (
        MetricKind.SUCCESS_RATE,
        MetricKind.DURATION_ACCURACY,
        MetricKind.FILAMENT_ACCURACY,
        MetricKind.THERMAL_DEVIATION,
        MetricKind.FAILED_WASTE,
        MetricKind.PRINT_HOURS,
        MetricKind.PRINT_FILAMENT_KG,
        MetricKind.PRINT_COST,
    )
)


def supports_calendar(kind: MetricKind) -> bool:
    return METRICS[kind].default_grain is not None or kind in CALENDAR_SCALARS


_PRINT_FILTERS = frozenset(MetricFilter) - {
    MetricFilter.SPOOL_FILAMENT,
    MetricFilter.SLICER,
}
_LIBRARY_FILTERS = frozenset(
    (MetricFilter.PERIOD, MetricFilter.COLLECTION, MetricFilter.MODEL)
)
_FLEET_FILTERS = frozenset((MetricFilter.PERIOD, MetricFilter.PRINTER))
_OUTCOMES = ("completed", "failed", "cancelled")


def _metric(
    *measurements: str,
    rate: str | None = None,
    source: MetricSource = MetricSource.PRINT_JOB,
    keys: tuple[str, ...] = (),
    calendar: CalendarGrain | None = None,
    permission: MetricPermission = MetricPermission.COLLECTION_VIEW,
    filters: frozenset[MetricFilter] = _PRINT_FILTERS,
    query_class: QueryClass = QueryClass.INTERACTIVE,
    ranking: MetricRanking | None = None,
) -> MetricDefinition:
    shape = (
        MetricShape.CALENDAR
        if calendar is not None
        else MetricShape.BREAKDOWN
        if keys
        else MetricShape.SCALAR
    )
    outputs = dict.fromkeys(measurements, MetricValueKind.MEASUREMENT)
    if rate is not None:
        outputs[rate] = MetricValueKind.RATE
    return MetricDefinition(
        shape,
        source,
        query_class,
        filters,
        permission,
        keys,
        MappingProxyType(outputs),
        calendar,
        ranking,
    )


METRICS: Mapping[MetricKind, MetricDefinition] = MappingProxyType(
    {
        MetricKind.MONTHLY_PRINTER_TOTALS: _metric(
            *_OUTCOMES,
            "filament_g",
            "total_cost",
            keys=("printer_id", "printer_name"),
            calendar=CalendarGrain.MONTH,
        ),
        MetricKind.PRINT_OUTCOMES: _metric(*_OUTCOMES, calendar=CalendarGrain.DAY),
        MetricKind.FAILURES_BY_CATEGORY: _metric("failed", keys=("failure_category",)),
        # The same failures split by printer, so a cause can say where it comes from.
        MetricKind.FAILURES_BY_PRINTER: _metric(
            "failed", keys=("printer_id", "failure_category")
        ),
        MetricKind.SUCCESS_RATE: _metric(rate="success_rate"),
        MetricKind.PRINT_HOURS: _metric("print_hours"),
        MetricKind.PRINT_FILAMENT_KG: _metric("filament_kg"),
        MetricKind.PRINT_COST: _metric("total_cost"),
        MetricKind.COST_PER_COMPLETED_PRINT: _metric(rate="cost_per_print"),
        MetricKind.FAILED_WASTE: _metric(
            "measured_grams",
            "estimated_grams",
            "recorded_cost",
            "estimated_cost",
            keys=("waste_currency",),
        ),
        MetricKind.DURATION_ACCURACY: _metric(
            "p50",
            "p90",
            keys=("printer_id", "spool_filament_id", "slicer_name"),
            filters=_PRINT_FILTERS | {MetricFilter.SPOOL_FILAMENT, MetricFilter.SLICER},
        ),
        MetricKind.FILAMENT_ACCURACY: _metric(rate="actual_to_estimated"),
        MetricKind.QUEUE_WAIT: _metric(
            "p50_seconds",
            "p95_seconds",
            keys=("printer_id",),
            permission=MetricPermission.SUPERUSER,
        ),
        MetricKind.DISPATCH_RETRIES: _metric(
            "retries",
            source=MetricSource.DISPATCH,
            keys=("printer_id",),
            permission=MetricPermission.SUPERUSER,
        ),
        MetricKind.BETWEEN_FAILURES: _metric(
            "mean_prints",
            "mean_hours",
            source=MetricSource.FAILURE_INTERVAL,
            keys=("printer_id",),
            permission=MetricPermission.SUPERUSER,
        ),
        MetricKind.PRINTER_UTILIZATION: _metric(
            "offline_seconds",
            "maintenance_seconds",
            "unknown_seconds",
            rate="utilization",
            source=MetricSource.PRINTER_STATE_INTERVAL,
            keys=("printer_id",),
            permission=MetricPermission.PRINTER_VIEW,
            filters=_FLEET_FILTERS,
            query_class=QueryClass.BATCH,
        ),
        MetricKind.SINCE_MAINTENANCE: _metric(
            "elapsed_hours",
            "print_hours",
            source=MetricSource.MAINTENANCE,
            keys=("printer_id", "category"),
            permission=MetricPermission.SUPERUSER,
            filters=_FLEET_FILTERS,
        ),
        MetricKind.TOP_MODELS: _metric(
            "completed",
            source=MetricSource.MODEL_PRINT_COUNTS,
            keys=("model_id",),
            ranking=MetricRanking(RankedSubject.MODEL, RankingSort.COMPLETED),
        ),
        MetricKind.REPRINT_RATE: _metric(
            rate="reprint_rate", source=MetricSource.MODEL_PRINT_COUNTS
        ),
        MetricKind.UNPRINTED_MODELS: _metric(
            "completed",
            source=MetricSource.MODEL_PRINT_COUNTS,
            keys=("model_id",),
            filters=_LIBRARY_FILTERS,
            ranking=MetricRanking(RankedSubject.MODEL, None),
        ),
        MetricKind.PRINTED_REVISIONS: _metric(
            "revisions",
            keys=("model_id",),
            ranking=MetricRanking(RankedSubject.MODEL, RankingSort.REVISIONS),
        ),
        MetricKind.COLLECTION_TOTALS: _metric(
            *_OUTCOMES,
            "print_hours",
            "filament_kg",
            "total_cost",
            keys=("collection_id",),
            ranking=MetricRanking(RankedSubject.COLLECTION, RankingSort.COMPLETED),
        ),
        MetricKind.LIBRARY_GROWTH: _metric(
            "artifacts",
            "bytes",
            source=MetricSource.ARTIFACT,
            calendar=CalendarGrain.MONTH,
            filters=_LIBRARY_FILTERS,
        ),
        MetricKind.MATERIAL_CONSUMPTION: _metric(
            "filament_kg", keys=("material_type", "material_brand")
        ),
        MetricKind.EFFECTIVE_COST_PER_KG: _metric(
            rate="cost_per_kg", keys=("material_type", "material_brand")
        ),
        MetricKind.SPOOL_CONSUMPTION: _metric("filament_kg", keys=("spool_id",)),
        MetricKind.THERMAL_STABILITY: _metric(
            "stddev_c",
            source=MetricSource.THERMAL_SAMPLES,
            keys=("printer_id", "material_type", "sensor"),
            permission=MetricPermission.COLLECTION_AND_PRINTER_VIEW,
            query_class=QueryClass.BATCH,
        ),
        MetricKind.THERMAL_DEVIATION: _metric(
            "mean_deviation_c",
            source=MetricSource.THERMAL_SUMMARY,
            keys=("printer_id", "material_type", "sensor"),
            permission=MetricPermission.COLLECTION_AND_PRINTER_VIEW,
        ),
        MetricKind.HEATUP_TIME: _metric(
            "mean_seconds",
            source=MetricSource.THERMAL_SUMMARY,
            keys=("printer_id", "material_type", "sensor"),
            permission=MetricPermission.COLLECTION_AND_PRINTER_VIEW,
        ),
    }
)
