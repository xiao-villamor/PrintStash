"""Recognize source restoration and changes to the analytics layout."""

from datetime import datetime, timedelta
from hashlib import sha256

from sqlmodel import Session

from app.core.time import ensure_utc
from app.db.models import AnalyticsProjectionState, LibraryRevision
from app.modules.analytics.configuration import DuckDBConfig
from app.modules.analytics.layout import PRINT_FACT
from app.modules.analytics.statistics_facts import STATISTICS_TABLES

_PRINT_LAYOUT = 9
_LAYOUT_FINGERPRINT = sha256(
    repr(
        (
            _PRINT_LAYOUT,
            PRINT_FACT,
            tuple(
                (table.kind, table.columns, table.values) for table in STATISTICS_TABLES
            ),
        )
    ).encode()
).hexdigest()
INSUFFICIENT_PROJECTION_SPACE = "analytics_insufficient_projection_space"
# The monthly report reads a stable subset of columns shared by compatible layouts.
_READABLE_LAYOUTS = {1, 2, 3, 4, 5, 6, 7, _PRINT_LAYOUT}
_VERIFICATION_INTERVAL = timedelta(days=1)


def expected_generation(
    session: Session, config: DuckDBConfig
) -> AnalyticsProjectionState:
    source = session.get_one(LibraryRevision, 1)
    return AnalyticsProjectionState(
        source_epoch=source.epoch,
        destination=sha256(config.destination.encode()).hexdigest(),
        layout=_PRINT_LAYOUT,
        layout_fingerprint=_LAYOUT_FINGERPRINT,
    )


def needs_rebuild(session: Session, config: DuckDBConfig) -> bool:
    current = session.get(AnalyticsProjectionState, 1)
    desired = expected_generation(session, config)
    return (
        current is None
        or current.source_epoch != desired.source_epoch
        or current.destination != desired.destination
        or current.layout != desired.layout
        or current.layout_fingerprint != desired.layout_fingerprint
        or config.may_need_rebuild()
    )


def readable_generation(session: Session, config: DuckDBConfig) -> bool:
    current = session.get(AnalyticsProjectionState, 1)
    if current is None or config.may_need_rebuild():
        return False
    desired = expected_generation(session, config)
    return (
        current.source_epoch == desired.source_epoch
        and current.destination == desired.destination
        and current.layout in _READABLE_LAYOUTS
    )


def verification_due(session: Session, now: datetime) -> bool:
    current = session.get(AnalyticsProjectionState, 1)
    return (
        current is None
        or current.verified_at is None
        or ensure_utc(current.verified_at) + _VERIFICATION_INTERVAL <= ensure_utc(now)
    )
