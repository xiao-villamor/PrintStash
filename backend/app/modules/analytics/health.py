"""Operational visibility into the print projection's committed progress."""

import json
from datetime import datetime

from sqlalchemy import func, select
from sqlmodel import Session, col

from app.core.time import ensure_utc
from app.db.models import AnalyticsChange, AnalyticsFactKind, Job, JobKind, JobState
from app.modules.analytics.configuration import (
    AnalyticsUnavailableReason,
    analytics_configuration,
)
from app.modules.analytics.generation import (
    INSUFFICIENT_PROJECTION_SPACE,
    needs_rebuild,
    readable_generation,
)


def projection_health(session: Session) -> dict[str, object]:
    config = analytics_configuration()
    if isinstance(config, AnalyticsUnavailableReason):
        return {"ok": True, "available": False, "reason": config.value}
    pending = session.execute(
        select(func.count())
        .select_from(AnalyticsChange)
        .where(
            col(AnalyticsChange.fact_kind) == AnalyticsFactKind.PRINT_JOB,
            col(AnalyticsChange.applied_revision) < col(AnalyticsChange.revision),
        )
    ).scalar_one()
    rebuilding = needs_rebuild(session, config)
    available = not rebuilding or readable_generation(session, config)
    reason = "rebuilding"
    if rebuilding:
        latest = session.execute(
            select(col(Job.status_json))
            .where(
                col(Job.kind) == JobKind.ANALYTICS_PROJECT,
                col(Job.state) == JobState.FAILED,
            )
            .order_by(col(Job.finished_at).desc(), col(Job.id).desc())
            .limit(1)
        ).scalar_one_or_none()
        if latest and json.loads(latest).get("error") == INSUFFICIENT_PROJECTION_SPACE:
            reason = "insufficient_disk_space"
        if not available:
            return {
                "ok": True,
                "available": False,
                "reason": reason,
                "pending_changes": pending,
            }
    completed_at = latest_projection_at(session)
    as_of = completed_at.isoformat() if completed_at is not None else None
    return {
        "ok": True,
        "available": True,
        **({"reason": reason} if rebuilding else {}),
        "pending_changes": pending,
        "last_projection_at": as_of,
        "as_of": as_of,
    }


def latest_projection_at(session: Session) -> datetime | None:
    completed_at = session.execute(
        select(func.max(col(Job.finished_at))).where(
            col(Job.kind) == JobKind.ANALYTICS_PROJECT,
            col(Job.state) == JobState.COMPLETED,
        )
    ).scalar_one()
    return ensure_utc(completed_at) if completed_at is not None else None
