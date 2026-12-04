"""Background execution of the analytics outbox."""

from collections.abc import Callable
from datetime import datetime, timedelta

from sqlmodel import Session

from app.core.config import settings
from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import (
    AnalyticsProjectionState,
    JobKind,
    LaneName,
    ReconcileCursor,
    WorkPriority,
)
from app.db.session import get_session_factory
from app.modules.analytics.configuration import DuckDBConfig, configured_analytics
from app.modules.analytics.generation import (
    expected_generation,
    needs_rebuild,
    verification_due,
)
from app.modules.analytics.outbox import pending_query
from app.modules.work import events, nudge
from app.modules.work.contracts import JobContext, JobDefinition, Step, WorkItem
from app.modules.work.sources import idle_window

logger = get_logger(__name__)

_SUBJECT = "print_jobs"
_RETRY_DELAY = timedelta(seconds=30)


class PrintProjectionSource:
    def pending(self, session: Session, *, now: datetime, limit: int) -> list[WorkItem]:
        config = configured_analytics()
        if limit <= 0 or config is None:
            return []
        parked = idle_window(session, JobKind.ANALYTICS_PROJECT)
        if parked is not None and now < parked[1]:
            return []
        if (
            not needs_rebuild(session, config)
            and not verification_due(session, now)
            and session.exec(pending_query().limit(1)).first() is None
        ):
            return []
        return [WorkItem(subject_key=_SUBJECT, priority=WorkPriority.BACKFILL)]

    def next_due(self, session: Session, *, now: datetime) -> datetime | None:
        if configured_analytics() is None:
            return None
        parked = idle_window(session, JobKind.ANALYTICS_PROJECT)
        return parked[1] if parked is not None and now < parked[1] else None


def _project(ctx: JobContext) -> None:
    config = configured_analytics()
    if config is None:
        raise RuntimeError("Analytics was disabled before the projection started")
    with get_session_factory().scoped_session() as session:
        generation = expected_generation(session, config)
        active = session.get(AnalyticsProjectionState, 1)
        rebuild = needs_rebuild(session, config)
        now = utcnow()
        verify = (
            not rebuild
            and verification_due(session, now)
            and session.exec(pending_query().limit(1)).first() is None
        )

        def verify_or_rebuild(proof: Callable[[], bool]) -> bool:
            nonlocal verify
            if not verify or proof():
                return rebuild
            if session.exec(pending_query().limit(1)).first() is not None:
                verify = False
                return rebuild
            logger.warning("Print analytics projection differs from its source")
            return True

        if isinstance(config, DuckDBConfig):
            from app.modules.analytics import duckdb_projection

            config.path.parent.mkdir(parents=True, exist_ok=True)
            rebuild = verify_or_rebuild(
                lambda: duckdb_projection.projection_matches(session, config.path)
            )
            if rebuild:
                duckdb_projection.rebuild_print_projection(session, config.path)
            count = duckdb_projection.project_print_jobs(session, config.path)
            statistics_count = duckdb_projection.project_statistics(
                session, config.path
            )
        else:
            from app.modules.analytics import clickhouse_projection

            with clickhouse_projection.connect(config) as client:
                rebuild = (
                    rebuild
                    or not clickhouse_projection.projection_exists(client)
                    or verify_or_rebuild(
                        lambda: clickhouse_projection.projection_matches(
                            session, client
                        )
                    )
                )
                if rebuild:
                    clickhouse_projection.rebuild_print_projection(session, client)
                count = clickhouse_projection.project_print_jobs(session, client)
                statistics_count = clickhouse_projection.project_statistics(
                    session, client
                )
        changed = rebuild or count > 0 or statistics_count > 0
        if changed or verify:
            generation.verified_at = (
                now if rebuild or verify else active.verified_at if active else None
            )
            previous = active.applied_generation if active is not None else 0
            generation.applied_generation = previous + int(changed)
            session.merge(generation)
        session.commit()
    if changed:
        events.analytics_changed()
    ctx.update(result={"projected_print_jobs": count})


def _park_failed_projection(session: Session, _subject: str, _error: str) -> None:
    cursor = session.get(ReconcileCursor, JobKind.ANALYTICS_PROJECT)
    if cursor is None:
        cursor = ReconcileCursor(source=JobKind.ANALYTICS_PROJECT)
    now = utcnow()
    cursor.idle_since = now
    cursor.idle_until = now + _RETRY_DELAY
    session.add(cursor)


def nudge_projection() -> None:
    if settings.analytics_url.get_secret_value():
        nudge(JobKind.ANALYTICS_PROJECT)


def definition() -> JobDefinition:
    return JobDefinition(
        name=JobKind.ANALYTICS_PROJECT,
        lane=LaneName.MAINTENANCE,
        steps=(Step("analytics.project.print_jobs", _project),),
        source=PrintProjectionSource(),
        on_failure=_park_failed_projection,
        retry=lambda _session, _subject: configured_analytics() is not None,
        label="Print analytics projection",
        drain=True,
    )
