"""Recognize source restoration and changes to the analytics layout."""

from datetime import datetime, timedelta
from hashlib import sha256

from sqlmodel import Session

from app.core.time import ensure_utc
from app.db.models import AnalyticsProjectionState, LibraryRevision
from app.modules.analytics.configuration import AnalyticsConfig

_PRINT_LAYOUT = 1
_VERIFICATION_INTERVAL = timedelta(days=1)


def expected_generation(
    session: Session, config: AnalyticsConfig
) -> AnalyticsProjectionState:
    source = session.get_one(LibraryRevision, 1)
    return AnalyticsProjectionState(
        source_epoch=source.epoch,
        destination=sha256(config.destination.encode()).hexdigest(),
        layout=_PRINT_LAYOUT,
    )


def needs_rebuild(session: Session, config: AnalyticsConfig) -> bool:
    current = session.get(AnalyticsProjectionState, 1)
    desired = expected_generation(session, config)
    return (
        current is None
        or current.source_epoch != desired.source_epoch
        or current.destination != desired.destination
        or current.layout != desired.layout
        or config.may_need_rebuild()
    )


def verification_due(session: Session, now: datetime) -> bool:
    current = session.get(AnalyticsProjectionState, 1)
    return (
        current is None
        or current.verified_at is None
        or ensure_utc(current.verified_at) + _VERIFICATION_INTERVAL <= ensure_utc(now)
    )
