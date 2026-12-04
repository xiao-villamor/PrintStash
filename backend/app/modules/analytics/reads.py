"""A revision-specific read can wait for exactly the requested source write."""

from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from time import monotonic, sleep
from typing import Literal

from pydantic import BaseModel
from sqlmodel import Session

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
from app.modules.analytics.metric_reads import (
    Calendar,
    MetricFilters,
    MetricProjectionObservation,
    MetricReport,
    MetricStoreUnavailable,
    read_metric,
)
from app.modules.analytics.outbox import pending_query
from app.modules.analytics.print_facts import MonthlyPrinterTotals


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


def catalog_metric(
    session: Session,
    user: User,
    kind: MetricKind,
    filters: MetricFilters = MetricFilters(),
    *,
    calendar: Calendar | None = None,
) -> MetricReport | MonthlyAnalyticsUnavailable:
    """Read the configured, compatible projection without waiting for outbox work."""
    config = analytics_configuration()
    if isinstance(config, AnalyticsUnavailableReason):
        return MonthlyAnalyticsUnavailable(reason=config)
    # The legacy monthly report can use older layouts. Catalog entries need
    # their full fact and dimension layouts, including the frozen rate fields.
    if needs_rebuild(session, config):
        return MonthlyAnalyticsUnavailable(reason=AnalyticsUnavailableReason.REBUILDING)
    state = session.get_one(AnalyticsProjectionState, 1)
    observed = MetricProjectionObservation(
        generation=state.applied_generation,
        pending_fact_changes=session.exec(pending_query().limit(1)).first() is not None,
    )
    from app.modules.analytics.duckdb_metrics import DuckDBMetricReader

    try:
        rows = read_metric(
            DuckDBMetricReader(config.path),
            session,
            user,
            kind,
            filters,
            calendar=calendar,
        )
    except MetricStoreUnavailable:
        return MonthlyAnalyticsUnavailable(
            reason=AnalyticsUnavailableReason.ENGINE_UNAVAILABLE
        )
    return MetricReport(observed, rows)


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
