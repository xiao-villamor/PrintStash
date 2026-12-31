"""Calendar series bound to one authorized, persisted insight evaluation."""

from datetime import UTC, datetime, time, timedelta

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc
from app.db.models import InsightFinding, User
from app.modules.analytics.catalog_findings import subject_permission
from app.modules.analytics.insight_buckets import DAILY_EVIDENCE
from app.modules.analytics.insight_catalog import (
    DIRECT_INSIGHT_DEFINITIONS,
    INSIGHT_DEFINITIONS,
)
from app.modules.analytics.metric_catalog import CalendarGrain, MetricKind
from app.modules.analytics.metric_reads import Measurement, MetricRow, Rate, WeekStart
from app.modules.analytics.metric_series import CalendarSeriesReport
from app.modules.analytics.operational_insights import (
    OPERATIONAL_EVIDENCE,
    IdlePrinterEvidence,
)


class InsightSeriesReport(CalendarSeriesReport):
    insight_id: int


def read_insight_series(
    session: Session,
    actor: User,
    metric: MetricKind,
    finding_id: int,
    observed_through: datetime,
) -> InsightSeriesReport:
    finding = session.exec(
        select(InsightFinding).where(
            InsightFinding.id == finding_id,
            subject_permission(session, actor),
            col(InsightFinding.resolved_at).is_(None),
        )
    ).first()
    if finding is None:
        raise OperationError("insight_not_found", kind=ErrorKind.NOT_FOUND)
    operational = finding.operational_payload is not None
    spec = (
        DIRECT_INSIGHT_DEFINITIONS[finding.kind]
        if operational
        else INSIGHT_DEFINITIONS[finding.kind]
    )
    if metric != spec.metric:
        raise OperationError("insight_not_found", kind=ErrorKind.NOT_FOUND)
    observed_at = ensure_utc(finding.observed_through)
    if observed_at != observed_through:
        raise OperationError("insight_changed", kind=ErrorKind.CONFLICT)

    rows: list[MetricRow] = []
    if finding.operational_payload is not None:
        evidence = OPERATIONAL_EVIDENCE.validate_json(finding.operational_payload)
        bucket = observed_at.date()
        start = datetime.combine(bucket, time.min, tzinfo=UTC)
        end = start + timedelta(days=1)
        if isinstance(evidence, IdlePrinterEvidence):
            measurement = Measurement(evidence.observed_idle_seconds, 1)
        else:
            measurement = Measurement(evidence.required_grams, 1)
        rows.append(MetricRow({"bucket": bucket}, 1, {"observation": measurement}))
    else:
        end = observed_at
        start = end - timedelta(days=INSIGHT_DEFINITIONS[finding.kind].window_days)
        if finding.daily_evidence is not None:
            rows = [
                MetricRow(
                    {"bucket": day.bucket},
                    day.n,
                    {"observation": Rate(day.flagged, day.n, day.n)},
                )
                for day in DAILY_EVIDENCE.validate_json(finding.daily_evidence)
            ]
    return InsightSeriesReport(
        metric=metric,
        insight_id=finding_id,
        step=CalendarGrain.DAY,
        tz="UTC",
        week_start=WeekStart.MONDAY,
        starts_at=start,
        ends_at=end,
        as_of=observed_at,
        coverage=[row.n for row in rows],
        rows=rows,
    )
