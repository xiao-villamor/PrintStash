"""A revision-specific read can wait for exactly the requested source write."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from functools import lru_cache
from time import monotonic, sleep
from typing import Literal

from pydantic import BaseModel
from sqlmodel import Session

from app.core.config import settings
from app.db.models import (
    AnalyticsChange,
    AnalyticsFactKind,
    AnalyticsProjectionState,
    LibraryRevision,
)
from app.db.session import get_session_factory
from app.modules.analytics.configuration import (
    AnalyticsConfig,
    DuckDBConfig,
    configured_analytics,
)
from app.modules.analytics.health import projection_health
from app.modules.analytics.print_facts import MonthlyPrinterTotals


class AnalyticsUnavailableReason(StrEnum):
    DISABLED = "disabled"
    REBUILDING = "rebuilding"
    DEPENDENCY_UNAVAILABLE = "dependency_unavailable"
    ENGINE_UNAVAILABLE = "engine_unavailable"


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
    if not settings.analytics_url.get_secret_value():
        return None
    epoch = session.get_one(LibraryRevision, 1).epoch
    change = session.get_one(AnalyticsChange, (AnalyticsFactKind.PRINT_JOB, job_id))
    return f"{epoch}.{job_id}.{change.revision}"


def monthly_report(
    limit: int, offset: int, fresh: PrintRevision | None
) -> MonthlyAnalyticsReport | MonthlyAnalyticsUnavailable:
    config = configured_analytics()
    if config is None:
        reason = (
            AnalyticsUnavailableReason.DEPENDENCY_UNAVAILABLE
            if settings.analytics_url.get_secret_value()
            else AnalyticsUnavailableReason.DISABLED
        )
        return MonthlyAnalyticsUnavailable(reason=reason)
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
    if isinstance(config, DuckDBConfig):
        from duckdb import Error as EngineError
    else:
        from clickhouse_connect.driver.exceptions import ClickHouseError as EngineError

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


@lru_cache(maxsize=128)
def _cached_monthly_rows(
    config: AnalyticsConfig, limit: int, offset: int, _epoch: str, _generation: int
) -> tuple[MonthlyPrinterTotals, ...]:
    return _monthly_rows(config, limit, offset)


def _monthly_rows(
    config: AnalyticsConfig, limit: int, offset: int
) -> tuple[MonthlyPrinterTotals, ...]:
    if isinstance(config, DuckDBConfig):
        from app.modules.analytics.duckdb_projection import projected_monthly_totals

        return tuple(projected_monthly_totals(config.path, limit=limit, offset=offset))
    else:
        from app.modules.analytics.clickhouse_projection import (
            QueryClass,
            connect,
            projected_monthly_totals,
        )

        with connect(config, read=QueryClass.INTERACTIVE) as client:
            return tuple(projected_monthly_totals(client, limit=limit, offset=offset))
