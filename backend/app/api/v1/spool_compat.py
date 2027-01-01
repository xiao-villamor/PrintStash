"""Spoolman HTTP operations for authenticated local inventory clients."""

import asyncio
import time
from typing import Annotated, TypedDict
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Path, Query, WebSocket
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

from app.api.live_access import SocketAccess
from app.core.security import (
    get_current_user,
    oauth2_scheme,
    require_auth,
    require_superuser,
)
from app.core.time import ensure_utc, utcnow
from app.db.integer_range import MAX_INTEGER
from app.db.models import LocalSpool, User
from app.db.session import get_session, get_session_factory
from app.modules.identity.auth import verify_access_token
from app.modules.printing.spool_inventory import compat, stock
from app.modules.work import events
from app.schemas.spool_compat import LengthUse, SpoolRecord, WeightUse

Admin = Annotated[User, Depends(require_superuser)]
Database = Annotated[Session, Depends(get_session)]
SpoolId = Annotated[int, Path(gt=0, le=MAX_INTEGER)]


router = APIRouter(prefix="/spool", tags=["inventory"])


@router.get("", dependencies=[Depends(require_superuser)])
def list_spools(
    session: Database,
    allow_archived: bool = False,
    offset: Annotated[int, Query(ge=0, le=MAX_INTEGER)] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 1000,
) -> list[SpoolRecord]:
    return compat.records(session, allow_archived, offset, limit)


@router.get("/{spool_id}", dependencies=[Depends(require_superuser)])
def get_spool(spool_id: SpoolId, session: Database) -> SpoolRecord:
    return compat.record(compat.roll(session, spool_id))


@router.put("/{spool_id}/use", dependencies=[Depends(require_auth)])
def use_spool(
    spool_id: SpoolId,
    payload: LengthUse | WeightUse,
    actor: Admin,
    session: Database,
    idempotency_key: Annotated[UUID | None, Header()] = None,
) -> SpoolRecord:
    return stock.report_usage(
        session, actor, spool_id, payload, idempotency_key or uuid4()
    )


class _SpoolNotice(TypedDict):
    id: int
    added: bool


def _authorized(token: str) -> bool:
    with get_session_factory().scoped_session() as session:
        user = get_current_user(payload=verify_access_token(token), session=session)
        return user is not None and user.is_superuser and user.deleted_at is None


def _snapshot(spool_id: int) -> SpoolRecord | None:
    with get_session_factory().scoped_session() as session:
        row = session.get(LocalSpool, spool_id)
        return compat.record(row) if row is not None else None


async def _listen(websocket: WebSocket) -> None:
    while (await websocket.receive())["type"] != "websocket.disconnect":
        pass


@router.websocket("")
async def spool_stream(websocket: WebSocket) -> None:
    token = await oauth2_scheme(websocket)
    confirmed_at = time.monotonic()
    if not token or not await run_in_threadpool(_authorized, token):
        await websocket.close(code=1008)
        return
    bus = websocket.app.state.event_bus

    async def allowed() -> bool:
        return await run_in_threadpool(_authorized, token)

    access = SocketAccess(websocket, allowed, confirmed_at=confirmed_at)
    sending = asyncio.Lock()

    async def deliver(notice: _SpoolNotice) -> None:
        async with sending:
            snapshot = await run_in_threadpool(_snapshot, notice["id"])
            if snapshot is not None:
                await access.send(
                    {
                        "resource": "spool",
                        "type": "added" if notice["added"] else "updated",
                        "date": ensure_utc(utcnow()).isoformat(),
                        "payload": snapshot.model_dump(mode="json"),
                    }
                )

    try:
        async with sending:
            await bus.subscribe(events.SPOOL_CHANNEL, deliver)
            await websocket.accept()
        await access.serve(_listen(websocket))
    finally:
        await bus.unsubscribe(events.SPOOL_CHANNEL, deliver)
