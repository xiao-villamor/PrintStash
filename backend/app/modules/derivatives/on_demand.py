"""Durable demand for on-demand derivatives (``DerivativeGroup.demand``)."""

from __future__ import annotations

from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import File, JobKind

from . import policy, records
from .kinds import group


def request(session: Session, file: File, definition: JobKind) -> None:
    """Persist demand once; polling never resets a failure or starts native work."""
    from app.modules.work import nudge

    demand = group(definition).demand
    if demand is None:
        raise ValueError(f"{definition.value} derives without demand")
    policy.lock(session)
    policy.require_enabled(session, definition)
    session.refresh(file)
    if getattr(file, demand) is None:
        setattr(file, demand, utcnow())
        session.add(file)
    needed = records.needed(
        session, file, group(definition).recipes_for(file.file_type), now=utcnow()
    )
    # Release the request connection before the hint opens its own Session.
    # The persisted demand remains authoritative if the hint is lost.
    session.commit()
    if needed:
        nudge(definition)
