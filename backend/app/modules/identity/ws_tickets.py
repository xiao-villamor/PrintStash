"""One-use, scope-bound tickets shared by HTTP and WebSocket processes."""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta

from sqlalchemy import delete
from sqlmodel import Session, col

from app.core.time import ensure_utc, utcnow
from app.db.models import User, WebSocketTicket
from app.db.session import get_session_factory
from app.modules.identity.auth import SessionIdentity, resolve_session

TTL_SECONDS = 30
EVENTS_SCOPE = "events"


def _digest(ticket: str) -> str:
    return hashlib.sha256(ticket.encode()).hexdigest()


def issue(session: Session, user: User, scope: str) -> str:
    if user.id is None:
        raise ValueError("unpersisted ticket owner")
    ticket = secrets.token_urlsafe(32)
    now = utcnow()
    session.execute(
        delete(WebSocketTicket).where(col(WebSocketTicket.expires_at) <= now)
    )
    session.add(
        WebSocketTicket(
            digest=_digest(ticket),
            user_id=user.id,
            auth_version=user.auth_version,
            scope=scope,
            expires_at=now + timedelta(seconds=TTL_SECONDS),
        )
    )
    session.commit()
    return ticket


def consume(ticket: str, scope: str) -> SessionIdentity | None:
    # Delete before validation so even a wrong-scope presentation burns the
    # ticket. Concurrent consumers cannot both receive the same row.
    with get_session_factory().scoped_session() as session:
        entry = session.execute(
            delete(WebSocketTicket)
            .where(col(WebSocketTicket.digest) == _digest(ticket))
            .returning(
                col(WebSocketTicket.user_id),
                col(WebSocketTicket.auth_version),
                col(WebSocketTicket.scope),
                col(WebSocketTicket.expires_at),
            )
        ).one_or_none()
        session.commit()
        if (
            entry is None
            or entry.scope != scope
            or ensure_utc(entry.expires_at) <= utcnow()
        ):
            return None
        identity = SessionIdentity(entry.user_id, entry.auth_version)
        return identity if resolve_session(session, identity) is not None else None


def printer_scope(printer_id: int) -> str:
    return f"printer:{printer_id}"
