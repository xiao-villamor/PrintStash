"""Calendar series assembled from the authorized DuckDB metric catalog."""

from datetime import datetime

from pydantic import BaseModel, Field
from sqlmodel import Session

from app.db.models import User
from app.modules.analytics.health import latest_projection_at
from app.modules.analytics.metric_catalog import (
    CalendarGrain,
    MetricKind,
    supports_calendar,
)
from app.modules.analytics.metric_labels import MetricLabels, metric_labels
from app.modules.analytics.metric_ranking import RankingCut
from app.modules.analytics.metric_reads import (
    Calendar,
    MetricFilters,
    MetricProjectionObservation,
    MetricRow,
    RankingReport,
    RankingTotals,
    WeekStart,
)
from app.modules.analytics.reads import (
    MonthlyAnalyticsUnavailable,
    catalog_metric,
    catalog_ranking,
)


class CalendarSeriesReport(BaseModel):
    metric: MetricKind
    step: CalendarGrain
    tz: str
    week_start: WeekStart
    starts_at: datetime | None = Field(serialization_alias="from")
    ends_at: datetime | None = Field(serialization_alias="to")
    as_of: datetime | None
    coverage: list[int]
    rows: list[MetricRow]


class MetricSeriesReport(CalendarSeriesReport):
    projection: MetricProjectionObservation


def read_metric_series(
    session: Session,
    user: User,
    kind: MetricKind,
    filters: MetricFilters,
    calendar: Calendar,
) -> MetricSeriesReport | MonthlyAnalyticsUnavailable:
    if not supports_calendar(kind):
        raise ValueError("This metric has no calendar series")
    report = catalog_metric(session, user, kind, filters, calendar=calendar)
    if isinstance(report, MonthlyAnalyticsUnavailable):
        return report
    return MetricSeriesReport(
        metric=kind,
        step=calendar.grain,
        tz=calendar.timezone,
        week_start=calendar.week_start,
        starts_at=filters.start_at,
        ends_at=filters.end_at,
        as_of=latest_projection_at(session),
        projection=report.projection,
        coverage=[row.n for row in report.rows],
        rows=report.rows,
    )


class MetricReportRead(BaseModel):
    """One catalog metric over a period, grouped by its keys, with their names."""

    metric: MetricKind
    starts_at: datetime | None = Field(serialization_alias="from")
    ends_at: datetime | None = Field(serialization_alias="to")
    as_of: datetime | None
    projection: MetricProjectionObservation
    rows: list[MetricRow]
    labels: MetricLabels
    ranking: RankingTotals | None = None


def read_metric_report(
    session: Session,
    user: User,
    kind: MetricKind,
    filters: MetricFilters,
    cut: RankingCut | None = None,
) -> MetricReportRead | MonthlyAnalyticsUnavailable:
    report = (
        catalog_metric(session, user, kind, filters)
        if cut is None
        else catalog_ranking(session, user, kind, filters, cut)
    )
    if isinstance(report, MonthlyAnalyticsUnavailable):
        return report
    return MetricReportRead(
        metric=kind,
        starts_at=filters.start_at,
        ends_at=filters.end_at,
        as_of=latest_projection_at(session),
        projection=report.projection,
        rows=report.rows,
        labels=metric_labels(session, report.rows),
        ranking=report.totals if isinstance(report, RankingReport) else None,
    )
