"""Database fences: leases that coordinate work across every process.

A fence is one ``work_fences`` row. An exclusive fence (``restore``,
``backup``) has a fixed name and one holder. A shared fence (a storage
retention, a destructive storage operation) gets a unique name under a prefix,
so any number can be held at once and a checker asks whether any live one
exists. Every fence expires on its own: its holder heartbeats, and a crashed
holder's fence stops counting at ``expires_at``. Nothing here overrides a
filesystem recovery journal; that remains the authority for an interrupted
restore (see ``app.runtime.migration_journal``).
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.time import ensure_utc, utcnow
from app.db.affected import affected
from app.db.models import WorkFence
from app.db.session import get_session_factory

RESTORE = "restore"
BACKUP = "backup"
RETENTION_PREFIX = "retain:"
DESTRUCTIVE_PREFIX = "destroy:"


class FenceHeld(Exception):
    """An exclusive fence is already held by another live holder."""

    def __init__(self, name: str, holder: str) -> None:
        super().__init__(f"{name} held by {holder}")
        self.name = name
        self.holder = holder


def _ttl() -> timedelta:
    return timedelta(seconds=settings.fence_ttl_seconds)


def _sweep(session: Session, now: datetime) -> None:
    affected(session, delete(WorkFence).where(col(WorkFence.expires_at) <= now))


def invalidate_read(session: Session, key: str) -> None:
    """Retire outstanding observations in the same transaction as a local write."""
    affected(session, delete(WorkFence).where(col(WorkFence.name) == f"read:{key}"))


@dataclass(frozen=True)
class ReadTicket:
    key: str
    holder: str
    expires_at: datetime

    @property
    def expired(self) -> bool:
        return utcnow() >= self.expires_at


def begin_read(session: Session, key: str) -> ReadTicket:
    """Issue a single-use ticket while the caller holds the subject's write lock."""
    invalidate_read(session, key)
    now = utcnow()
    ticket = ReadTicket(key, uuid.uuid4().hex, now + _ttl())
    session.add(
        WorkFence(
            name=f"read:{key}",
            holder=ticket.holder,
            reason="pending_read",
            acquired_at=now,
            heartbeat_at=now,
            expires_at=ticket.expires_at,
        )
    )
    return ticket


def read_is_current(session: Session, ticket: ReadTicket) -> bool:
    """Check a pending operation without consuming its publication ticket."""
    holder = session.exec(
        select(col(WorkFence.holder)).where(col(WorkFence.name) == f"read:{ticket.key}")
    ).first()
    return holder == ticket.holder and not ticket.expired


def consume_read(session: Session, ticket: ReadTicket) -> bool:
    """Claim the result once, atomically with the caller's publication."""
    claimed = affected(
        session,
        delete(WorkFence).where(
            col(WorkFence.name) == f"read:{ticket.key}",
            col(WorkFence.holder) == ticket.holder,
        ),
    )
    return bool(claimed) and not ticket.expired


def acquire(
    name: str, *, holder: str, reason: str, now: datetime | None = None
) -> WorkFence:
    """Take an exclusive fence, replacing an expired one; raise if live."""
    now = now or utcnow()
    with get_session_factory().scoped_session() as session:
        _sweep(session, now)
        existing = session.get(WorkFence, name)
        if existing is not None:
            if existing.holder == holder:
                existing.heartbeat_at = now
                existing.expires_at = now + _ttl()
                session.add(existing)
                session.commit()
                session.refresh(existing)
                return existing
            # Rollback expires the row, which its holder may release meanwhile.
            holder = existing.holder
            session.rollback()
            raise FenceHeld(name, holder)
        fence = WorkFence(
            name=name,
            holder=holder,
            reason=reason[:64],
            acquired_at=now,
            heartbeat_at=now,
            expires_at=now + _ttl(),
        )
        session.add(fence)
        try:
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            winner = session.get(WorkFence, name)
            raise FenceHeld(name, winner.holder if winner else "unknown") from exc
        session.refresh(fence)
        return fence


def acquire_shared(prefix: str, *, holder: str, reason: str) -> str:
    """Take one of any number of fences under ``prefix``; returns its name."""
    name = f"{prefix}{uuid.uuid4().hex}"
    now = utcnow()
    with get_session_factory().scoped_session() as session:
        session.add(
            WorkFence(
                name=name,
                holder=holder,
                reason=reason[:64],
                acquired_at=now,
                heartbeat_at=now,
                expires_at=now + _ttl(),
            )
        )
        session.commit()
    return name


def release(name: str, *, holder: str) -> bool:
    with get_session_factory().scoped_session() as session:
        removed = affected(
            session,
            delete(WorkFence).where(
                col(WorkFence.name) == name, col(WorkFence.holder) == holder
            ),
        )
        session.commit()
    return bool(removed)


def release_lost(prefix: str, *, owners: Collection[str]) -> int:
    """Drop fences under ``prefix`` whose ``owner:token`` holder names no owner.

    For leases that nothing outside their holding process depends on. A fence
    that protects bytes keeps its holder's full expiry.
    """
    with get_session_factory().scoped_session() as session:
        lost = [
            (name, holder)
            for name, holder in session.exec(
                select(WorkFence.name, WorkFence.holder).where(
                    col(WorkFence.name).startswith(prefix)
                )
            ).all()
            if holder.rpartition(":")[0] not in owners
        ]
        for name, holder in lost:
            affected(
                session,
                delete(WorkFence).where(
                    col(WorkFence.name) == name, col(WorkFence.holder) == holder
                ),
            )
        session.commit()
    return len(lost)


def heartbeat(holder: str, *, now: datetime | None = None) -> int:
    """Extend every fence ``holder`` owns; returns how many it renewed."""
    now = now or utcnow()
    with get_session_factory().scoped_session() as session:
        renewed = affected(
            session,
            update(WorkFence)
            .where(col(WorkFence.holder) == holder, col(WorkFence.expires_at) > now)
            .values(heartbeat_at=now, expires_at=now + _ttl()),
        )
        session.commit()
    return renewed


def get(
    name: str, *, now: datetime | None = None, session: Session | None = None
) -> WorkFence | None:
    """The live fence ``name``, or ``None``.

    A caller inside an open transaction passes its ``session`` so the read
    joins it instead of opening a second connection mid-transaction.
    """
    now = now or utcnow()
    if session is not None:
        fence = session.get(WorkFence, name)
        if fence is None or ensure_utc(fence.expires_at) <= now:
            return None
        return fence
    with get_session_factory().scoped_session() as own:
        fence = own.get(WorkFence, name)
        if fence is None or ensure_utc(fence.expires_at) <= now:
            return None
        own.expunge(fence)
        return fence


def is_held(name: str, *, now: datetime | None = None) -> bool:
    return get(name, now=now) is not None


def any_held(
    prefix: str, *, except_holder: str | None = None, now: datetime | None = None
) -> bool:
    now = now or utcnow()
    with get_session_factory().scoped_session() as session:
        statement = select(WorkFence.name).where(
            col(WorkFence.name).startswith(prefix), col(WorkFence.expires_at) > now
        )
        if except_holder is not None:
            statement = statement.where(WorkFence.holder != except_holder)
        return session.exec(statement.limit(1)).first() is not None


def held_by(holder: str) -> list[str]:
    with get_session_factory().scoped_session() as session:
        return list(
            session.exec(select(WorkFence.name).where(WorkFence.holder == holder)).all()
        )
