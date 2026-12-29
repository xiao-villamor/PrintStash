"""Ask OctoPrint for a key while an administrator waits for it.

The key never leaves the server: the browser holds the ID of the request, and the
connection test and the save look the key up. OctoPrint is asked only during ``wait``,
so the exchange ends when nobody waits any more.
"""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from enum import StrEnum

from printstash_core.printers.octoprint import OctoPrintError
from printstash_core.printers.octoprint_keys import (
    KeyGranted,
    KeyWithheld,
    collect_key,
    request_key,
)
from sqlalchemy import delete, or_
from sqlmodel import Session, col

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import OctoPrintKeyRequest
from app.db.session import get_session_factory

_APP = "PrintStash"
_LASTS = timedelta(minutes=5)
_HOLD = timedelta(seconds=20)
_ASK_EVERY_SECONDS = 1.0
# OctoPrint forgets a request after five seconds without a question about it.
_FORGOTTEN_AFTER = timedelta(seconds=4)


class KeyRequestState(StrEnum):
    WAITING = "waiting"
    ALLOWED = "allowed"
    REFUSED = "refused"
    EXPIRED = "expired"


def normal_address(address: str) -> str:
    return address.strip().rstrip("/")


def _owned(session: Session, owner_id: int, request_id: str) -> OctoPrintKeyRequest:
    row = session.get(OctoPrintKeyRequest, request_id, populate_existing=True)
    if row is None or row.owner_user_id != owner_id:
        raise OperationError(
            "octoprint_key_request_not_found", kind=ErrorKind.NOT_FOUND
        )
    return row


def _is_over(row: OctoPrintKeyRequest, now: datetime) -> bool:
    return now >= ensure_utc(row.expires_at)


def _unavailable(exc: OctoPrintError) -> OperationError:
    return OperationError(exc.code, kind=ErrorKind.UPSTREAM)


async def ask(owner_id: int, address: str) -> str:
    """Ask the OctoPrint at ``address`` for a key and return the request's ID.

    An administrator waits for one key at a time: an earlier request is forgotten.
    """
    address = normal_address(address)
    try:
        app_token = await request_key(address, _APP)
    except OctoPrintError as exc:
        raise _unavailable(exc) from exc
    now = utcnow()
    row = OctoPrintKeyRequest(
        id=secrets.token_urlsafe(24),
        owner_user_id=owner_id,
        address=address,
        app_token=app_token,
        answered_at=now,
        expires_at=now + _LASTS,
    )
    request_id = row.id
    with get_session_factory().scoped_session() as session:
        session.execute(
            delete(OctoPrintKeyRequest).where(
                or_(
                    col(OctoPrintKeyRequest.owner_user_id) == owner_id,
                    col(OctoPrintKeyRequest.expires_at) <= now,
                )
            )
        )
        session.add(row)
        session.commit()
    return request_id


async def _collect(address: str, app_token: str) -> KeyGranted | KeyWithheld | None:
    """The answer, or ``None`` when OctoPrint gave none this time."""
    try:
        return await collect_key(address, app_token)
    except OctoPrintError:
        return None


def _settle(
    owner_id: int,
    request_id: str,
    answer: KeyGranted | KeyWithheld | None,
    now: datetime,
) -> KeyRequestState:
    with get_session_factory().scoped_session() as session:
        row = _owned(session, owner_id, request_id)
        if _is_over(row, now):
            state = KeyRequestState.EXPIRED
        elif row.api_key is not None:
            return KeyRequestState.ALLOWED
        elif isinstance(answer, KeyGranted):
            row.api_key = answer.api_key
            row.expires_at = now + _LASTS
            state = KeyRequestState.ALLOWED
        elif answer is KeyWithheld.CLOSED:
            silent = now - ensure_utc(row.answered_at) >= _FORGOTTEN_AFTER
            state = KeyRequestState.EXPIRED if silent else KeyRequestState.REFUSED
        else:
            if answer is KeyWithheld.PENDING:
                row.answered_at = now
            state = KeyRequestState.WAITING
        if state in (KeyRequestState.EXPIRED, KeyRequestState.REFUSED):
            session.delete(row)
        session.commit()
        return state


async def wait(
    owner_id: int, request_id: str, *, leaves: Callable[[float], Awaitable[bool]]
) -> KeyRequestState:
    """Follow a request until it is decided, for a while, or until the caller leaves.

    ``leaves`` pauses for the seconds given, and tells whether the caller left meanwhile.
    """
    with get_session_factory().scoped_session() as session:
        row = _owned(session, owner_id, request_id)
        address, app_token = row.address, row.app_token
        if row.api_key is not None and not _is_over(row, utcnow()):
            return KeyRequestState.ALLOWED
    until = utcnow() + _HOLD
    while True:
        answer = await _collect(address, app_token)
        now = utcnow()
        state = _settle(owner_id, request_id, answer, now)
        if (
            state is not KeyRequestState.WAITING
            or now >= until
            or await leaves(_ASK_EVERY_SECONDS)
        ):
            return state


def forget(session: Session, owner_id: int, request_id: str) -> None:
    session.delete(_owned(session, owner_id, request_id))


def key_for(session: Session, owner_id: int, request_id: str, address: str) -> str:
    """The key an allowed request obtained, for the address it was asked at alone."""
    row = _owned(session, owner_id, request_id)
    if (
        row.api_key is None
        or _is_over(row, utcnow())
        or row.address != normal_address(address)
    ):
        raise OperationError("octoprint_key_request_unusable", kind=ErrorKind.CONFLICT)
    return row.api_key
