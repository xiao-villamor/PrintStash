"""Evaluate insights from a current committed DuckDB projection."""

from datetime import datetime, timedelta

from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    ACTIVE_JOB_STATES,
    AnalyticsProjectionState,
    InsightEvaluation,
    InsightKind,
    Job,
    JobKind,
    LaneName,
    ReconcileCursor,
    WorkPriority,
)
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.analytics.catalog_findings import reconcile_catalog
from app.modules.analytics.configuration import DuckDBConfig, configured_analytics
from app.modules.analytics.generation import needs_rebuild
from app.modules.analytics.insight_catalog import evaluate_comparisons
from app.modules.analytics.insight_subscriptions import notify_opened_insights
from app.modules.analytics.insights import evaluate_duration, reconcile_duration
from app.modules.analytics.operational_insights import evaluate_operations
from app.modules.analytics.outbox import pending_query
from app.modules.work import events
from app.modules.work.contracts import JobContext, JobDefinition, Step, WorkItem
from app.modules.work.sources import ScheduleSource, idle_window


def _ready_generation(session: Session, config: DuckDBConfig) -> tuple[str, int] | None:
    if (
        needs_rebuild(session, config)
        or session.exec(pending_query().limit(1)).first() is not None
    ):
        return None
    state = session.get_one(AnalyticsProjectionState, 1)
    return state.source_epoch, state.applied_generation


def _schedule(session: Session) -> str | None:
    config = configured_analytics()
    if config is None or _ready_generation(session, config) is None:
        return None
    return "0 * * * *"


_SCHEDULE = ScheduleSource(JobKind.ANALYTICS_INSIGHTS, _schedule)
_REFRESH_INTERVAL = timedelta(seconds=15)
_RETRY_DELAY = timedelta(seconds=30)


class InsightSource:
    def pending(self, session: Session, *, now: datetime, limit: int) -> list[WorkItem]:
        config = configured_analytics()
        if (
            config is None
            or limit <= 0
            or (generation := _ready_generation(session, config)) is None
        ):
            return []
        parked = idle_window(session, JobKind.ANALYTICS_INSIGHTS)
        if parked is not None and ensure_utc(now) < parked[1]:
            return []
        running = session.exec(
            select(Job.id)
            .where(
                Job.kind == JobKind.ANALYTICS_INSIGHTS,
                col(Job.state).in_(ACTIVE_JOB_STATES),
            )
            .limit(1)
        ).first()
        if running is not None:
            return []
        due = self._refresh_due(session, generation, now)
        if due is not None:
            if due > now:
                return []
            epoch, applied = generation
            return [
                WorkItem(
                    subject_key=f"generation/{epoch}/{applied}",
                    priority=WorkPriority.BACKFILL,
                )
            ]
        return list(_SCHEDULE.pending(session, now=now, limit=limit))

    def next_due(self, session: Session, *, now: datetime) -> datetime | None:
        config = configured_analytics()
        if config is None or (generation := _ready_generation(session, config)) is None:
            return None
        parked = idle_window(session, JobKind.ANALYTICS_INSIGHTS)
        if parked is not None and ensure_utc(now) < parked[1]:
            return parked[1]
        return self._refresh_due(session, generation, now) or _SCHEDULE.next_due(
            session, now=now
        )

    @staticmethod
    def _refresh_due(
        session: Session, generation: tuple[str, int], now: datetime
    ) -> datetime | None:
        row = session.get(InsightEvaluation, InsightKind.DURATION_DRIFT)
        if row is None:
            return now
        if (row.source_epoch, row.source_generation) == generation:
            return None
        due = ensure_utc(row.evaluated_through) + _REFRESH_INTERVAL
        return due if now.utcoffset() is not None else due.replace(tzinfo=None)


def _evaluate(ctx: JobContext) -> None:
    config = configured_analytics()
    if config is None:
        return
    scheduled = "@" in ctx.subject_key
    through = (
        datetime.fromisoformat(ctx.subject_key.split("@", 1)[1])
        if scheduled
        else ensure_utc(utcnow())
    )
    factory = get_session_factory()
    with factory.scoped_session() as session:
        expected = _ready_generation(session, config)
    if expected is None or ctx.cancelled():
        return
    if not scheduled and ctx.subject_key != f"generation/{expected[0]}/{expected[1]}":
        return
    findings = evaluate_duration(config.path, through)
    comparisons = evaluate_comparisons(config.path, through)
    with factory.scoped_session() as session:
        operations = evaluate_operations(session, config.path)
    if ctx.cancelled():
        return

    with factory.scoped_session() as session:
        # Reserve SQLite's writer before rechecking the version. On PostgreSQL
        # the projection row serializes this check with generation publication.
        begin_write(session, immediate=True)
        session.exec(select(AnalyticsProjectionState).with_for_update()).first()
        if _ready_generation(session, config) != expected:
            return
        duration_changed = reconcile_duration(session, through, findings)
        catalog_changed = reconcile_catalog(session, through, comparisons, operations)
        if duration_changed or catalog_changed:
            if duration_changed:
                session.flush()
                watermark = session.get_one(
                    InsightEvaluation, InsightKind.DURATION_DRIFT
                )
                watermark.source_epoch, watermark.source_generation = expected
            notify_opened_insights(session, through)
            session.commit()
            events.analytics_insights_changed()
            ctx.update(
                result={
                    "active_duration_findings": len(findings),
                    "active_comparison_findings": len(comparisons),
                }
            )


def _park_failed_insights(session: Session, _subject: str, _error: str) -> None:
    cursor = session.get(ReconcileCursor, JobKind.ANALYTICS_INSIGHTS)
    if cursor is None:
        cursor = ReconcileCursor(source=JobKind.ANALYTICS_INSIGHTS)
    cursor.idle_since = utcnow()
    cursor.idle_until = cursor.idle_since + _RETRY_DELAY
    session.add(cursor)


def definition() -> JobDefinition:
    return JobDefinition(
        name=JobKind.ANALYTICS_INSIGHTS,
        lane=LaneName.MAINTENANCE,
        steps=(Step("analytics.insights.evaluate_duration", _evaluate),),
        source=InsightSource(),
        label="Print insights",
        on_failure=_park_failed_insights,
        survives_restore=False,
    )
