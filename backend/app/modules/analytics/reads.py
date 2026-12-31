"""A revision-specific read can wait for exactly the requested source write."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from time import monotonic, sleep
from typing import Literal

from pydantic import BaseModel
from sqlmodel import Session, col, select

from app.db.models import (
    AnalyticsChange,
    AnalyticsFactKind,
    AnalyticsProjectionState,
    LibraryRevision,
    User,
)
from app.db.session import get_session_factory
from app.modules.analytics.configuration import (
    AnalyticsUnavailableReason,
    DuckDBConfig,
    analytics_configuration,
    configured_analytics,
)
from app.modules.analytics.generation import needs_rebuild
from app.modules.analytics.health import projection_health
from app.modules.analytics.metric_catalog import MetricKind
from app.modules.analytics.metric_ranking import RankingCut, read_ranking
from app.modules.analytics.metric_reads import (
    Calendar,
    MetricFilters,
    MetricProjectionObservation,
    MetricReader,
    MetricReport,
    MetricRow,
    MetricStoreUnavailable,
    RankedRows,
    RankingReport,
    read_metric,
)
from app.modules.analytics.outbox import pending_query
from app.modules.analytics.print_facts import DashboardPrint, MonthlyPrinterTotals


class MonthlyAnalyticsUnavailable(BaseModel):
    status: Literal["unavailable"] = "unavailable"
    reason: AnalyticsUnavailableReason


class MonthlyAnalyticsReport(BaseModel):
    status: Literal["ready"] = "ready"
    as_of: datetime | None
    pending_changes: int
    stale: bool
    rows: list[MonthlyPrinterTotals]


@dataclass(frozen=True)
class PrintRevision:
    source_epoch: str
    job_id: int
    revision: int

    @classmethod
    def parse(cls, fresh: str) -> "PrintRevision":
        epoch, job_id, revision = fresh.split(".")
        return cls(epoch, int(job_id), int(revision))


def revision_receipt(session: Session, job_id: int) -> str | None:
    if configured_analytics() is None:
        return None
    epoch = session.get_one(LibraryRevision, 1).epoch
    change = session.get_one(AnalyticsChange, (AnalyticsFactKind.PRINT_JOB, job_id))
    return f"{epoch}.{job_id}.{change.revision}"


def monthly_report(
    limit: int, offset: int, fresh: PrintRevision | None
) -> MonthlyAnalyticsReport | MonthlyAnalyticsUnavailable:
    config = analytics_configuration()
    if isinstance(config, AnalyticsUnavailableReason):
        return MonthlyAnalyticsUnavailable(reason=config)
    deadline = monotonic() + 2
    while True:
        with get_session_factory().scoped_session() as session:
            status = projection_health(session)
            if not status["available"]:
                return MonthlyAnalyticsUnavailable(
                    reason=AnalyticsUnavailableReason.REBUILDING
                )
            active = session.get(AnalyticsProjectionState, 1)
            stamp = (active.source_epoch, active.applied_generation) if active else None
            if "reason" in status:
                ready = False
            elif fresh is None:
                ready = status["pending_changes"] == 0
            else:
                change = session.get(
                    AnalyticsChange, (AnalyticsFactKind.PRINT_JOB, fresh.job_id)
                )
                source_epoch = session.get_one(LibraryRevision, 1).epoch
                ready = (
                    fresh.source_epoch == source_epoch
                    and change is not None
                    and change.applied_revision >= fresh.revision
                )
        if ready or fresh is None or monotonic() >= deadline:
            break
        sleep(0.05)
    from duckdb import Error as EngineError

    try:
        if stamp is None or status.get("reason"):
            rows = _monthly_rows(config, limit, offset)
        else:
            rows = _cached_monthly_rows(config, limit, offset, *stamp)
    except EngineError:
        return MonthlyAnalyticsUnavailable(
            reason=AnalyticsUnavailableReason.ENGINE_UNAVAILABLE
        )
    return MonthlyAnalyticsReport.model_validate(
        {
            "as_of": status["last_projection_at"],
            "pending_changes": status["pending_changes"],
            "stale": not ready,
            "rows": rows,
        }
    )


def _observed[Read](
    session: Session, read: Callable[[MetricReader, bool], Read]
) -> tuple[MetricProjectionObservation, Read] | MonthlyAnalyticsUnavailable:
    """Read the configured, compatible projection without waiting for outbox work."""
    config = analytics_configuration()
    if isinstance(config, AnalyticsUnavailableReason):
        return MonthlyAnalyticsUnavailable(reason=config)
    # The legacy monthly report can use older layouts. Catalog entries need
    # their full fact and dimension layouts, including the frozen rate fields.
    if needs_rebuild(session, config):
        return MonthlyAnalyticsUnavailable(reason=AnalyticsUnavailableReason.REBUILDING)
    stamp = select(col(AnalyticsProjectionState.applied_generation)).where(
        col(AnalyticsProjectionState.id) == 1
    )
    generation = session.exec(stamp).one()
    pending = session.exec(pending_query().limit(1)).first() is not None
    observed = MetricProjectionObservation(
        generation=generation, pending_fact_changes=pending
    )
    from app.modules.analytics.duckdb_metrics import DuckDBMetricReader

    reader = DuckDBMetricReader(config.path)
    try:
        # A settled projection lets current grants scope it by collection
        # instead of shipping every visible print. If a change was pending,
        # or lands or is applied during the read, scope print by print.
        result = read(reader, not pending)
        if not pending and (
            session.exec(pending_query().limit(1)).first() is not None
            or session.exec(stamp).one() != generation
        ):
            result = read(reader, False)
    except MetricStoreUnavailable:
        return MonthlyAnalyticsUnavailable(
            reason=AnalyticsUnavailableReason.ENGINE_UNAVAILABLE
        )
    return observed, result


def catalog_metric(
    session: Session,
    user: User,
    kind: MetricKind,
    filters: MetricFilters = MetricFilters(),
    *,
    calendar: Calendar | None = None,
) -> MetricReport | MonthlyAnalyticsUnavailable:
    """Read every group of one catalog metric."""

    def read(reader: MetricReader, settled: bool) -> list[MetricRow]:
        return read_metric(
            reader, session, user, kind, filters, calendar=calendar, settled=settled
        )

    result = _observed(session, read)
    if isinstance(result, MonthlyAnalyticsUnavailable):
        return result
    return MetricReport(*result)


def catalog_ranking(
    session: Session,
    user: User,
    kind: MetricKind,
    filters: MetricFilters,
    cut: RankingCut,
) -> RankingReport | MonthlyAnalyticsUnavailable:
    """Read the first groups of one catalog metric and the totals of all of them."""

    def read(reader: MetricReader, settled: bool) -> RankedRows:
        return read_ranking(reader, session, user, kind, filters, cut, settled=settled)

    result = _observed(session, read)
    if isinstance(result, MonthlyAnalyticsUnavailable):
        return result
    observed, ranked = result
    return RankingReport(observed, ranked.rows, ranked.totals)


def projected_dashboard_prints(
    session: Session, start_at: datetime | None, end_at: datetime
) -> list[DashboardPrint] | None:
    """Read the dashboard projection when it can replace the source safely."""
    config = configured_analytics()
    if config is None or needs_rebuild(session, config):
        return None
    if session.exec(pending_query().limit(1)).first() is not None:
        return None

    projection_stamp = select(
        col(AnalyticsProjectionState.source_epoch),
        col(AnalyticsProjectionState.applied_generation),
    ).where(col(AnalyticsProjectionState.id) == 1)
    before = session.exec(projection_stamp).one_or_none()
    if before is None:
        return None

    from duckdb import Error as EngineError

    from app.modules.analytics.duckdb_projection import dashboard_print_rows

    try:
        rows = dashboard_print_rows(config.path, start_at, end_at)
    except EngineError:
        return None

    # A worker can apply print facts and dimensions between these reads.
    # Fall back if a replay is pending or completed during the DuckDB read.
    if (
        session.exec(pending_query().limit(1)).first() is not None
        or session.exec(projection_stamp).one_or_none() != before
    ):
        return None
    return rows


@lru_cache(maxsize=128)
def _cached_monthly_rows(
    config: DuckDBConfig, limit: int, offset: int, _epoch: str, _generation: int
) -> tuple[MonthlyPrinterTotals, ...]:
    return _monthly_rows(config, limit, offset)


def _monthly_rows(
    config: DuckDBConfig, limit: int, offset: int
) -> tuple[MonthlyPrinterTotals, ...]:
    from app.modules.analytics.duckdb_projection import projected_monthly_totals

    return tuple(projected_monthly_totals(config.path, limit=limit, offset=offset))
