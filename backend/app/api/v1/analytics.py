"""Analytics reads and explicit insight actions."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import AwareDatetime, BaseModel
from sqlmodel import Session

from app.core.security import require_superuser, require_user
from app.core.time import ensure_utc
from app.db.models import InsightKind, JobKind, PrinterRole, User
from app.db.session import get_session
from app.modules.administration.runtime_config import get_config
from app.modules.analytics.catalog_findings import (
    CatalogInsight,
    OperationalInsight,
    active_catalog_findings,
)
from app.modules.analytics.fleet_series import (
    FleetHistory,
    FleetPeriod,
    read_fleet_history,
)
from app.modules.analytics.insight_actions import (
    ConfirmDurationCorrection,
    ConfirmMaintenance,
    DurationCorrectionReceipt,
    FeedbackCommand,
    confirm_duration_correction,
    confirm_maintenance_window,
    record_feedback,
)
from app.modules.analytics.insight_series import (
    InsightSeriesReport,
    read_insight_series,
)
from app.modules.analytics.insight_subscriptions import (
    set_insight_subscription,
    subscriptions_for_channel,
)
from app.modules.analytics.insights import DurationInsight, active_duration_findings
from app.modules.analytics.metric_catalog import (
    CalendarGrain,
    MetricKind,
    RankingSort,
    SortDirection,
)
from app.modules.analytics.metric_ranking import RankingCut
from app.modules.analytics.metric_reads import Calendar, MetricFilters, WeekStart
from app.modules.analytics.metric_series import (
    MetricReportRead,
    MetricSeriesReport,
    read_metric_report,
    read_metric_series,
)
from app.modules.analytics.reads import (
    MonthlyAnalyticsReport,
    MonthlyAnalyticsUnavailable,
    PrintRevision,
    monthly_report,
)
from app.modules.analytics.retention import (
    RetentionConfirmationRequired,
    RetentionConflict,
    RetentionSettings,
    UpdateRetention,
    read_retention,
    update_retention,
)
from app.modules.analytics.series import (
    TelemetrySeries,
    parse_series_names,
    read_series,
)
from app.modules.analytics.series_scope import resolve_series_scope
from app.modules.analytics.series_window import SeriesStep, SeriesWindowError
from app.modules.analytics.telemetry_sampling import (
    TelemetrySampling,
    UpdateTelemetrySampling,
    current_sampling,
    read_sampling,
    update_sampling,
)
from app.modules.analytics.telemetry_series import (
    TemperatureSeries,
    read_temperature_series,
)
from app.modules.identity.printer_rbac import require_printer_role
from app.modules.work import nudge
from app.schemas.fleet import MaintenanceWindowRead

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get(
    "/prints/monthly",
    dependencies=[Depends(require_superuser)],
    summary="Read projected monthly print totals by printer",
)
def monthly_prints(
    fresh: Annotated[
        str | None, Query(pattern=r"^[a-f0-9]{32}\.[1-9][0-9]{0,17}\.[1-9][0-9]{0,17}$")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> MonthlyAnalyticsReport | MonthlyAnalyticsUnavailable:
    revision = PrintRevision.parse(fresh) if fresh is not None else None
    return monthly_report(limit, offset, revision)


@router.get(
    "/printers/{printer_id}/temperatures",
    summary="Read bounded temperature bands for a printer",
)
def printer_temperature_series(
    printer_id: int,
    start_at: datetime,
    end_at: datetime,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> TemperatureSeries | MonthlyAnalyticsUnavailable:
    require_printer_role(session, current_user, printer_id, PrinterRole.VIEW)
    if ensure_utc(start_at) >= ensure_utc(end_at):
        raise HTTPException(status_code=422, detail="invalid_telemetry_range")
    return read_temperature_series(
        printer_id, start_at, end_at, interval=current_sampling(session).interval
    )


@router.get(
    "/series",
    summary="Read bounded telemetry series for a printer or print",
)
def printer_series(
    series: Annotated[str, Query(max_length=100)],
    printer_id: int | None = None,
    start_at: Annotated[datetime | None, Query(alias="from")] = None,
    end_at: Annotated[datetime | None, Query(alias="to")] = None,
    job_id: int | None = None,
    step: SeriesStep | Literal["auto"] = "auto",
    tz: Annotated[str, Query(max_length=100)] = "UTC",
    since: datetime | None = None,
    since_step: SeriesStep | None = None,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> TelemetrySeries | MonthlyAnalyticsUnavailable:
    try:
        scope = resolve_series_scope(
            session, current_user, printer_id, start_at, end_at, job_id
        )
        return read_series(
            scope.printer_id,
            parse_series_names(series),
            scope.start,
            scope.end,
            tz,
            None if step == "auto" else step,
            since,
            since_step,
            scope.job,
            interval=current_sampling(session).interval,
        )
    except SeriesWindowError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None


@router.get(
    "/metrics/{metric}",
    summary="Read one statistics catalog metric over a period",
)
def metric_report(
    metric: MetricKind,
    start_at: Annotated[datetime | None, Query(alias="from")] = None,
    end_at: Annotated[datetime | None, Query(alias="to")] = None,
    printer_id: int | None = None,
    collection_id: int | None = None,
    material_type: str | None = None,
    model_id: int | None = None,
    spool_filament_id: Annotated[int | None, Query(gt=0)] = None,
    slicer_name: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    limit: Annotated[
        int | None,
        Query(
            ge=1,
            le=100,
            description=(
                "Return only the first groups of a metric with one group per Model "
                "or collection, sorted before the cut. `ranking` then describes "
                "every group. Omit it to read them all."
            ),
        ),
    ] = None,
    sort_by: Annotated[
        RankingSort | None,
        Query(description="With `limit`: a name or measure. Defaults to the metric's."),
    ] = None,
    direction: Annotated[
        SortDirection | None,
        Query(description="With `limit`: names start at A, measures at the largest."),
    ] = None,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> MetricReportRead | MonthlyAnalyticsUnavailable:
    try:
        filters = MetricFilters(
            start_at=start_at,
            end_at=end_at,
            printer_id=printer_id,
            collection_id=collection_id,
            material_type=material_type,
            model_id=model_id,
            spool_filament_id=spool_filament_id,
            slicer_name=slicer_name,
        )
        if limit is None and (sort_by is not None or direction is not None):
            raise ValueError("An order requires a limit")
        cut = None if limit is None else RankingCut(limit, sort_by, direction)
        return read_metric_report(session, current_user, metric, filters, cut)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None


@router.get(
    "/metrics/{metric}/series",
    summary="Read a calendar series from the statistics metric catalog",
)
def metric_series(
    metric: MetricKind,
    step: CalendarGrain = CalendarGrain.DAY,
    tz: Annotated[str, Query(max_length=100)] = "UTC",
    week_start: WeekStart = WeekStart.MONDAY,
    start_at: Annotated[datetime | None, Query(alias="from")] = None,
    end_at: Annotated[datetime | None, Query(alias="to")] = None,
    printer_id: int | None = None,
    collection_id: int | None = None,
    material_type: str | None = None,
    model_id: int | None = None,
    spool_filament_id: Annotated[int | None, Query(gt=0)] = None,
    slicer_name: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    insight_id: Annotated[int | None, Query(gt=0)] = None,
    observed_through: AwareDatetime | None = None,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> MetricSeriesReport | InsightSeriesReport | MonthlyAnalyticsUnavailable:
    try:
        filters = MetricFilters(
            start_at=start_at,
            end_at=end_at,
            printer_id=printer_id,
            collection_id=collection_id,
            material_type=material_type,
            model_id=model_id,
            spool_filament_id=spool_filament_id,
            slicer_name=slicer_name,
        )
        calendar = Calendar(step, tz, week_start)
        if insight_id is not None:
            if (
                observed_through is None
                or filters != MetricFilters()
                or calendar != Calendar(CalendarGrain.DAY, "UTC")
            ):
                raise ValueError(
                    "Insight evidence requires its observation time and daily UTC buckets"
                )
            return read_insight_series(
                session, current_user, metric, insight_id, observed_through
            )
        if observed_through is not None:
            raise ValueError("An observation time requires an insight")
        return read_metric_series(session, current_user, metric, filters, calendar)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None


@router.get(
    "/fleet/history",
    dependencies=[Depends(require_superuser)],
    summary="Read administrative fleet utilization and state history",
)
def fleet_history(
    period: FleetPeriod = FleetPeriod.DAY,
    tz: Annotated[str, Query(max_length=100)] = "UTC",
    session: Session = Depends(get_session),
) -> FleetHistory | MonthlyAnalyticsUnavailable:
    end = datetime.now(UTC)
    start = end - timedelta(days=1 if period is FleetPeriod.DAY else 7)
    try:
        return read_fleet_history(session, start, end, tz, period)
    except SeriesWindowError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None


@router.get(
    "/insights/duration",
    summary="Read active printer duration insights",
)
def duration_insights(
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    printer_id: Annotated[int | None, Query(gt=0)] = None,
    filament_profile_id: Annotated[int | None, Query(gt=0)] = None,
    current_user: User = Depends(require_superuser),
    session: Session = Depends(get_session),
) -> list[DurationInsight]:
    return active_duration_findings(
        session,
        limit,
        user_id=current_user.id,
        printer_id=printer_id,
        filament_profile_id=filament_profile_id,
    )


@router.get(
    "/insights", summary="Read active statistical insights visible to the caller"
)
def catalog_insights(
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    printer_id: Annotated[int | None, Query(gt=0)] = None,
    model_id: Annotated[int | None, Query(gt=0)] = None,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[CatalogInsight | OperationalInsight]:
    return active_catalog_findings(
        session, current_user, limit, printer_id=printer_id, model_id=model_id
    )


@router.put("/insights/{finding_id}/feedback", status_code=204)
def set_insight_feedback(
    finding_id: int,
    body: FeedbackCommand,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> Response:
    record_feedback(session, finding_id, current_user, body)
    return Response(status_code=204)


@router.put(
    "/insights/duration/{finding_id}/correction",
)
def apply_duration_correction(
    finding_id: int,
    body: ConfirmDurationCorrection,
    current_user: User = Depends(require_superuser),
    session: Session = Depends(get_session),
) -> DurationCorrectionReceipt:
    return confirm_duration_correction(session, finding_id, current_user, body)


@router.put("/insights/{finding_id}/maintenance", response_model=MaintenanceWindowRead)
def schedule_insight_maintenance(
    finding_id: int,
    body: ConfirmMaintenance,
    current_user: User = Depends(require_superuser),
    session: Session = Depends(get_session),
):
    return confirm_maintenance_window(session, finding_id, current_user, body)


class InsightOptIn(BaseModel):
    enabled: bool


@router.get("/insight-subscriptions/{channel_id}")
def insight_subscriptions(
    channel_id: int,
    actor: User = Depends(require_superuser),
    session: Session = Depends(get_session),
) -> list[InsightKind]:
    return subscriptions_for_channel(session, actor, channel_id)


@router.put("/insight-subscriptions/{channel_id}/{kind}", status_code=204)
def update_insight_subscription(
    channel_id: int,
    kind: InsightKind,
    body: InsightOptIn,
    actor: User = Depends(require_superuser),
    session: Session = Depends(get_session),
) -> Response:
    set_insight_subscription(session, actor, channel_id, kind, body.enabled)
    return Response(status_code=204)


@router.get(
    "/telemetry/sampling",
    dependencies=[Depends(require_superuser)],
    summary="Read whether and how often printer telemetry is sampled",
)
def telemetry_sampling(session: Session = Depends(get_session)) -> TelemetrySampling:
    return read_sampling(get_config(session))


@router.put(
    "/telemetry/sampling",
    dependencies=[Depends(require_superuser)],
    summary="Turn printer telemetry on or off and choose its interval",
)
def set_telemetry_sampling(
    body: UpdateTelemetrySampling, session: Session = Depends(get_session)
) -> TelemetrySampling:
    result = update_sampling(session, get_config(session), body)
    session.commit()
    nudge(JobKind.ANALYTICS_TELEMETRY)
    return result


@router.get(
    "/telemetry/retention",
    dependencies=[Depends(require_superuser)],
    summary="Read the effective telemetry retention policy",
)
def telemetry_retention(session: Session = Depends(get_session)) -> RetentionSettings:
    return read_retention(get_config(session))


@router.put(
    "/telemetry/retention",
    dependencies=[Depends(require_superuser)],
    summary="Change the telemetry retention policy",
)
def set_telemetry_retention(
    body: UpdateRetention, session: Session = Depends(get_session)
) -> RetentionSettings:
    try:
        result = update_retention(session, get_config(session), body)
    except RetentionConflict:
        raise HTTPException(
            status_code=409, detail="telemetry_retention_changed"
        ) from None
    except RetentionConfirmationRequired:
        raise HTTPException(
            status_code=422, detail="telemetry_retention_confirmation_required"
        ) from None
    session.commit()
    return result
