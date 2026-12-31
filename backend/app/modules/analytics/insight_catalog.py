"""Declared statistical comparisons over the committed analytics facts."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from app.core.time import ensure_utc
from app.db.models import InsightKind
from app.modules.analytics.insight_buckets import InsightDay, daily_counts
from app.modules.analytics.insight_statistics import fisher_tail
from app.modules.analytics.metric_catalog import MetricKind, QueryClass


class InsightAudience(StrEnum):
    ADMIN = "admin"
    MODEL_VIEW = "model_view"
    MODEL_EDIT_PRINTER_PRINT = "model_edit_printer_print"


class InsightAction(StrEnum):
    OPEN_PRINTER = "open_printer"
    OPEN_MODEL = "open_model"
    CREATE_MAINTENANCE = "create_maintenance"
    APPLY_DURATION = "apply_duration"
    OPEN_ROUTING = "open_routing"
    OPEN_SPOOL = "open_spool"
    OPEN_HISTORY = "open_history"


@dataclass(frozen=True)
class InsightDefinition:
    audience: InsightAudience
    metric: MetricKind
    window_days: int
    min_samples: int
    min_gap: float
    min_relative_risk: float
    action: InsightAction | None = None
    query_class: QueryClass = QueryClass.BATCH


# Each kind uses a one-sided Fisher exact comparison of disjoint observations.
# BH is applied across the complete family before material effects are filtered.
INSIGHT_DEFINITIONS = {
    InsightKind.DURATION_DRIFT: InsightDefinition(
        InsightAudience.ADMIN,
        MetricKind.DURATION_ACCURACY,
        30,
        30,
        0.15,
        1,
        InsightAction.APPLY_DURATION,
    ),
    InsightKind.SEGMENT_FAILURE: InsightDefinition(
        InsightAudience.ADMIN,
        MetricKind.SUCCESS_RATE,
        30,
        30,
        0.10,
        1.5,
        InsightAction.OPEN_PRINTER,
    ),
    InsightKind.TEMPERATURE_FAILURE: InsightDefinition(
        InsightAudience.ADMIN, MetricKind.SUCCESS_RATE, 30, 30, 0.10, 1.5
    ),
    InsightKind.THERMAL_INSTABILITY: InsightDefinition(
        InsightAudience.ADMIN, MetricKind.THERMAL_DEVIATION, 30, 30, 0.10, 1.5
    ),
    InsightKind.FILAMENT_DRIFT: InsightDefinition(
        InsightAudience.ADMIN,
        MetricKind.FILAMENT_ACCURACY,
        30,
        30,
        0.15,
        1.5,
        InsightAction.OPEN_SPOOL,
    ),
    InsightKind.MAINTENANCE_DRIFT: InsightDefinition(
        InsightAudience.ADMIN,
        MetricKind.SUCCESS_RATE,
        365,
        30,
        0.10,
        1.5,
        InsightAction.CREATE_MAINTENANCE,
    ),
    InsightKind.PRINTER_DEGRADATION: InsightDefinition(
        InsightAudience.ADMIN,
        MetricKind.SUCCESS_RATE,
        60,
        30,
        0.10,
        1.5,
        InsightAction.OPEN_PRINTER,
    ),
    # One printer against every other printer over the same days and prints.
    InsightKind.PRINTER_FAILURE: InsightDefinition(
        InsightAudience.ADMIN,
        MetricKind.SUCCESS_RATE,
        30,
        30,
        0.10,
        1.5,
        InsightAction.OPEN_PRINTER,
    ),
    InsightKind.MODEL_FAILURE: InsightDefinition(
        InsightAudience.ADMIN,
        MetricKind.SUCCESS_RATE,
        30,
        30,
        0.10,
        1.5,
        InsightAction.OPEN_MODEL,
    ),
    InsightKind.FILAMENT_WASTE: InsightDefinition(
        InsightAudience.MODEL_VIEW,
        MetricKind.FAILED_WASTE,
        60,
        30,
        0.10,
        1.5,
        InsightAction.OPEN_MODEL,
    ),
    InsightKind.COST_DRIFT: InsightDefinition(
        InsightAudience.MODEL_VIEW,
        MetricKind.PRINT_COST,
        60,
        30,
        0.15,
        1.5,
        InsightAction.OPEN_MODEL,
    ),
}


@dataclass(frozen=True)
class DirectInsightDefinition:
    audience: InsightAudience
    metric: MetricKind
    action: InsightAction
    query_class: QueryClass


FLEET_IDLE_SECONDS = 30
FLEET_QUEUE_WAIT_MINUTES = 5
SPOOL_JOB_LIMIT = 500
MIN_QUEUE_FAILURES = 3
DIRECT_INSIGHT_DEFINITIONS = {
    InsightKind.FLEET_IMBALANCE: DirectInsightDefinition(
        InsightAudience.ADMIN,
        MetricKind.PRINTER_UTILIZATION,
        InsightAction.OPEN_ROUTING,
        QueryClass.BATCH,
    ),
    InsightKind.SPOOL_SHORTAGE: DirectInsightDefinition(
        InsightAudience.ADMIN,
        MetricKind.SPOOL_CONSUMPTION,
        InsightAction.OPEN_SPOOL,
        QueryClass.BATCH,
    ),
    InsightKind.QUEUE_RISK: DirectInsightDefinition(
        InsightAudience.MODEL_EDIT_PRINTER_PRINT,
        MetricKind.PRINT_OUTCOMES,
        InsightAction.OPEN_HISTORY,
        QueryClass.INTERACTIVE,
    ),
}


@dataclass(frozen=True)
class InsightComparison:
    kind: InsightKind
    printer_id: int | None
    model_id: int | None
    label: str
    n: int
    flagged: int
    reference_n: int
    reference_flagged: int
    daily_evidence: tuple[InsightDay, ...] = ()

    @property
    def subject(self) -> str:
        return f"{self.printer_id or ''}/{self.model_id or ''}/{self.label}"


@dataclass(frozen=True)
class ComparisonFinding:
    comparison: InsightComparison
    q_value: float


def significant_comparisons(
    comparisons: Iterable[InsightComparison],
) -> list[ComparisonFinding]:
    families = defaultdict(list)
    for row in comparisons:
        spec = INSIGHT_DEFINITIONS[row.kind]
        if min(row.n, row.reference_n) >= spec.min_samples:
            p = fisher_tail(row.flagged, row.n, row.reference_flagged, row.reference_n)
            # Visible model findings must not depend on tests over other Models.
            family = (
                row.model_id if spec.audience is InsightAudience.MODEL_VIEW else None
            )
            families[family].append((p, row))
    results = []
    for ordered in families.values():
        ordered.sort(key=lambda item: (item[0], item[1].kind, item[1].subject))
        q = 1.0
        for rank, (p, row) in reversed(list(enumerate(ordered, 1))):
            q = min(q, p * len(ordered) / rank)
            spec = INSIGHT_DEFINITIONS[row.kind]
            observed, baseline = (
                row.flagged / row.n,
                row.reference_flagged / row.reference_n,
            )
            if (
                q <= 0.05
                and observed - baseline >= spec.min_gap
                and observed >= baseline * spec.min_relative_risk
            ):
                results.append(ComparisonFinding(row, q))
    return results


# SQL returns target and reference counts using the same flag in each group.
# Candidate and reference partitions share neither print jobs nor time ranges.
_SEGMENTS = """
SELECT printer_id, NULL, label, n, flagged,
       sum(n) OVER w - n, sum(flagged) OVER w - flagged, days, flagged_days
FROM (
    SELECT printer_id, label, count(*) AS n, count_if(failed) AS flagged,
           histogram(day) AS days, histogram(day) FILTER (WHERE failed) AS flagged_days
    FROM (
        SELECT printer_id, day, failed, unnest([
          'Material · ' || material_type,
          'Brand · ' || material_brand,
          'Filament profile · ' || CAST(spool_filament_id AS VARCHAR),
          'Layer height · ' || CAST(layer_height_mm AS VARCHAR),
          'Infill · ' || CAST(infill_percent AS VARCHAR),
          'Supports · ' || CAST(support_material AS VARCHAR)
        ]) AS label
        FROM facts WHERE printer_id IS NOT NULL
    ) WHERE label IS NOT NULL GROUP BY printer_id, label
) WINDOW w AS (PARTITION BY label)
"""

_TEMPERATURE = """
SELECT printer_id, NULL, label, count_if(exposed), count_if(exposed AND failed),
       count_if(NOT exposed), count_if(NOT exposed AND failed),
       histogram(day) FILTER (WHERE exposed), histogram(day) FILTER (WHERE exposed AND failed)
FROM (
    SELECT printer_id, day, failed, unnest([
        material_type || ' · chamber <30 °C',
        material_type || ' · bed deviation ≥5 °C',
        material_type || ' · nozzle deviation ≥5 °C'
    ]) AS label, unnest([
        chamber_mean_c < 30, abs(bed_mean_deviation_c) >= 5, abs(nozzle_mean_deviation_c) >= 5
    ]) AS exposed
    FROM facts WHERE printer_id IS NOT NULL AND material_type IS NOT NULL
) WHERE exposed IS NOT NULL GROUP BY printer_id, label
"""

_THERMAL = """
, last_samples AS (
    SELECT f.id, f.printer_id, f.day, f.failed, stddev_pop(t.nozzle_c - t.nozzle_target_c) AS deviation
    FROM facts f JOIN printer_telemetry t ON t.print_job_id = f.id AND t.printer_id = f.printer_id
    WHERE f.finished_at IS NOT NULL AND t.sampled_at >= f.finished_at - INTERVAL 2 MINUTE
      AND t.sampled_at < f.finished_at AND t.nozzle_target_c > 0 AND t.nozzle_c IS NOT NULL
    GROUP BY f.id, f.printer_id, f.day, f.failed HAVING count(*) >= 12
), reference AS (
    SELECT *, median(deviation) FILTER (WHERE NOT failed) OVER w AS median_deviation
    FROM last_samples WINDOW w AS (PARTITION BY printer_id)
), compared AS (
    SELECT *, median(abs(deviation - median_deviation)) FILTER (WHERE NOT failed) OVER w AS mad
    FROM reference WINDOW w AS (PARTITION BY printer_id)
), thermal_flags AS (
    SELECT *, deviation > median_deviation + greatest(1, 3 * 1.4826 * mad) AS unstable
    FROM compared WHERE mad IS NOT NULL
)
SELECT printer_id, NULL, '',
       count_if(failed), count_if(failed AND unstable),
       count_if(NOT failed), count_if(NOT failed AND unstable),
       histogram(day) FILTER (WHERE failed), histogram(day) FILTER (WHERE failed AND unstable)
FROM thermal_flags GROUP BY printer_id
"""

_FILAMENT = """
SELECT printer_id, NULL, label, n, flagged, sum(n) OVER w - n, sum(flagged) OVER w - flagged, days, flagged_days
FROM (
    SELECT printer_id, material_type || ' · ' || direction AS label,
           count(*) AS n, count_if(drift) AS flagged,
           histogram(day) AS days, histogram(day) FILTER (WHERE drift) AS flagged_days
    FROM (
        SELECT printer_id, day, material_type,
               unnest(['above', 'below']) AS direction,
               unnest([filament_used_g >= 1.15 * filament_weight_g,
                       filament_used_g <= .85 * filament_weight_g]) AS drift
        FROM facts WHERE NOT failed AND printer_id IS NOT NULL AND material_type IS NOT NULL
          AND filament_used_g > 0 AND filament_weight_g > 0
    ) GROUP BY printer_id, label
) WINDOW w AS (PARTITION BY label)
"""

_MAINTENANCE = """
, latest_service AS (
    SELECT f.*, m.id AS service_id, m.category
    FROM facts f JOIN analytics_maintenance_event m
      ON m.printer_id = f.printer_id AND m.present AND m.performed_at <= f.occurred_at
    CROSS JOIN bounds b
    WHERE f.actual_duration_s > 0 AND m.performed_at >= b.ends - b.days * INTERVAL 1 DAY
    QUALIFY row_number() OVER (PARTITION BY f.id, m.category ORDER BY m.performed_at DESC, m.id DESC) = 1
), runs AS (
    SELECT *, coalesce(sum(actual_duration_s) OVER (
        PARTITION BY printer_id, service_id ORDER BY occurred_at, id
        ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
    ), 0) >= 300 * 3600 AS late
    FROM latest_service
)
SELECT printer_id, NULL, category, count_if(late), count_if(late AND failed),
       count_if(NOT late), count_if(NOT late AND failed),
       histogram(day) FILTER (WHERE late), histogram(day) FILTER (WHERE late AND failed)
FROM runs GROUP BY printer_id, category
"""

_DEGRADATION = """
SELECT printer_id, NULL, '', count_if(recent), count_if(recent AND failed),
       count_if(NOT recent), count_if(NOT recent AND failed),
       histogram(day) FILTER (WHERE recent), histogram(day) FILTER (WHERE recent AND failed)
FROM facts WHERE printer_id IS NOT NULL GROUP BY printer_id
"""

# Each printer's failures against the rest of the fleet's, in the same window.
_PRINTER_FAILURE = """
SELECT printer_id, NULL, '', n, flagged,
       sum(n) OVER () - n, sum(flagged) OVER () - flagged, days, flagged_days
FROM (
    SELECT printer_id, count(*) AS n, count_if(failed) AS flagged,
           histogram(day) AS days, histogram(day) FILTER (WHERE failed) AS flagged_days
    FROM facts WHERE printer_id IS NOT NULL GROUP BY printer_id
)
"""

_MODEL_FAILURE = """
SELECT printer_id, model_id, 'printer', n, flagged,
       sum(n) OVER w - n, sum(flagged) OVER w - flagged, days, flagged_days
FROM (
    SELECT printer_id, model_id, count(*) AS n, count_if(failed) AS flagged,
           histogram(day) AS days, histogram(day) FILTER (WHERE failed) AS flagged_days
    FROM facts WHERE model_id IS NOT NULL AND printer_id IS NOT NULL GROUP BY model_id, printer_id
) WINDOW w AS (PARTITION BY model_id)
UNION ALL
SELECT NULL, model_id, 'model', n, flagged,
       sum(n) OVER () - n, sum(flagged) OVER () - flagged, days, flagged_days
FROM (
    SELECT model_id, count(*) AS n, count_if(failed) AS flagged,
           histogram(day) AS days, histogram(day) FILTER (WHERE failed) AS flagged_days,
           count(DISTINCT printer_id) FILTER (WHERE failed) AS failing_printers
    FROM facts WHERE model_id IS NOT NULL AND printer_id IS NOT NULL
    GROUP BY model_id HAVING count(DISTINCT printer_id) >= 2
) QUALIFY failing_printers >= 2
"""

_WASTE = """
, measured AS (
    SELECT *, failed AND filament_used_g >= .5 * filament_weight_g AS waste
    FROM facts WHERE filament_used_g > 0 AND filament_weight_g > 0
)
SELECT NULL, model_id, '', count_if(recent), count_if(recent AND waste),
       count_if(NOT recent), count_if(NOT recent AND waste),
       histogram(day) FILTER (WHERE recent), histogram(day) FILTER (WHERE recent AND waste)
FROM measured WHERE model_id IS NOT NULL GROUP BY model_id
UNION ALL
SELECT printer_id, NULL, '', count_if(recent), count_if(recent AND waste),
       count_if(NOT recent), count_if(NOT recent AND waste),
       histogram(day) FILTER (WHERE recent), histogram(day) FILTER (WHERE recent AND waste)
FROM measured WHERE printer_id IS NOT NULL GROUP BY printer_id
UNION ALL
SELECT NULL, NULL, material_type, count_if(recent), count_if(recent AND waste),
       count_if(NOT recent), count_if(NOT recent AND waste),
       histogram(day) FILTER (WHERE recent), histogram(day) FILTER (WHERE recent AND waste)
FROM measured WHERE material_type IS NOT NULL GROUP BY material_type
"""

_COST = """
, measured AS (
    SELECT *, filament_weight_g * production_material_per_kg / 1000
           + (estimated_time_s::DOUBLE / actual_duration_s) * production_machine_cost AS estimate
    FROM facts WHERE NOT failed AND model_id IS NOT NULL AND NOT production_cost_estimated
      AND actual_duration_s > 0 AND estimated_time_s > 0 AND filament_weight_g > 0
), paired AS (
    SELECT model_id, day, recent,
           unnest([production_currency || ' · higher', production_currency || ' · lower']) AS label,
           unnest([production_total_cost >= 1.15 * estimate, production_total_cost <= .85 * estimate]) AS drift
    FROM measured WHERE estimate > 0 AND production_total_cost >= 0 AND production_currency = production_rate_currency
)
SELECT NULL, model_id, label, count_if(recent), count_if(recent AND drift),
       count_if(NOT recent), count_if(NOT recent AND drift),
       histogram(day) FILTER (WHERE recent), histogram(day) FILTER (WHERE recent AND drift)
FROM paired GROUP BY model_id, label
"""

_COMPARISONS = {
    InsightKind.SEGMENT_FAILURE: _SEGMENTS,
    InsightKind.TEMPERATURE_FAILURE: _TEMPERATURE,
    InsightKind.THERMAL_INSTABILITY: _THERMAL,
    InsightKind.FILAMENT_DRIFT: _FILAMENT,
    InsightKind.MAINTENANCE_DRIFT: _MAINTENANCE,
    InsightKind.PRINTER_DEGRADATION: _DEGRADATION,
    InsightKind.PRINTER_FAILURE: _PRINTER_FAILURE,
    InsightKind.MODEL_FAILURE: _MODEL_FAILURE,
    InsightKind.FILAMENT_WASTE: _WASTE,
    InsightKind.COST_DRIFT: _COST,
}


def catalog_kinds() -> tuple[InsightKind, ...]:
    return tuple(_COMPARISONS)


def evaluate_comparisons(path: Path, through: datetime) -> list[ComparisonFinding]:
    from app.modules.analytics.duckdb_projection import connect

    end = ensure_utc(through).replace(tzinfo=None)
    with connect(path) as engine:
        engine.begin()
        try:
            has_telemetry = engine.execute(
                "SELECT count(*) FROM information_schema.tables WHERE table_name = 'printer_telemetry'"
            ).fetchone()
            rows = []
            for kind, comparison in _COMPARISONS.items():
                if kind is InsightKind.THERMAL_INSTABILITY and not (
                    has_telemetry and has_telemetry[0]
                ):
                    continue
                groups = engine.execute(
                    """WITH bounds AS (SELECT ?::TIMESTAMP AS ends, ?::INTEGER AS days), facts AS (
                        SELECT p.*, p.occurred_at::DATE AS day, p.state = 'failed' AS failed,
                               p.occurred_at >= b.ends - INTERVAL 30 DAY AS recent
                        FROM print_job p CROSS JOIN bounds b
                        WHERE p.occurred_at >= b.ends - b.days * INTERVAL 1 DAY AND p.occurred_at < b.ends
                          AND p.state IN ('completed', 'failed')
                    ) """
                    + comparison,
                    [end, INSIGHT_DEFINITIONS[kind].window_days],
                ).fetchall()
                for (
                    printer,
                    model,
                    label,
                    n,
                    flagged,
                    ref_n,
                    ref_flagged,
                    days,
                    flagged_days,
                ) in groups:
                    rows.append(
                        InsightComparison(
                            kind,
                            printer,
                            model,
                            label,
                            n,
                            flagged,
                            ref_n,
                            ref_flagged,
                            daily_counts(days, flagged_days),
                        )
                    )
        finally:
            engine.rollback()
    return significant_comparisons(rows)
