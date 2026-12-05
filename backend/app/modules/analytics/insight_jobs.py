"""Evaluate duration insights from a current committed DuckDB projection."""

from datetime import datetime

from sqlmodel import Session, select

from app.db.models import AnalyticsProjectionState, JobKind, LaneName
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.analytics.configuration import DuckDBConfig, configured_analytics
from app.modules.analytics.generation import needs_rebuild
from app.modules.analytics.insights import evaluate_duration, reconcile_duration
from app.modules.analytics.outbox import pending_query
from app.modules.work.contracts import JobContext, JobDefinition, Step
from app.modules.work.sources import ScheduleSource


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


def _evaluate(ctx: JobContext) -> None:
    config = configured_analytics()
    if config is None:
        return
    through = datetime.fromisoformat(ctx.subject_key.split("@", 1)[1])
    factory = get_session_factory()
    with factory.scoped_session() as session:
        expected = _ready_generation(session, config)
    if expected is None or ctx.cancelled():
        return
    findings = evaluate_duration(config.path, through)
    if ctx.cancelled():
        return

    with factory.scoped_session() as session:
        # Reserve SQLite's writer before rechecking the version. On PostgreSQL
        # the projection row serializes this check with generation publication.
        begin_write(session, immediate=True)
        session.exec(select(AnalyticsProjectionState).with_for_update()).first()
        if _ready_generation(session, config) != expected:
            return
        if reconcile_duration(session, through, findings):
            session.commit()
            ctx.update(result={"active_duration_findings": len(findings)})


def definition() -> JobDefinition:
    return JobDefinition(
        name=JobKind.ANALYTICS_INSIGHTS,
        lane=LaneName.MAINTENANCE,
        steps=(Step("analytics.insights.evaluate_duration", _evaluate),),
        source=ScheduleSource(JobKind.ANALYTICS_INSIGHTS, _schedule),
        label="Printer duration insights",
        survives_restore=False,
    )
