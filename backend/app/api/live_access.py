"""The access an open WebSocket still has.

Opening a WebSocket authorizes it once, and it can then live for days. A
``SocketAccess`` keeps asking. It reads the database, where every process commits
its revocations, so it needs no notice from the process that made the change.
Both product sockets send through it: the events stream and the printer status
stream. ``docs/adr/0006-live-connection-access.md`` records the trade-offs.

No frame starts after ``MAX_AGE_SECONDS`` have passed since a revocation was
committed. The age of a confirmation counts from before its query began, so a
slow or stalled query shortens what it allows and never extends it.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from app.core.errors import OperationError
from app.core.logging import get_logger

logger = get_logger(__name__)

RECHECK_SECONDS = 2.0
MAX_AGE_SECONDS = 5.0
ALIVE_SECONDS = 5.0

ACCESS_WITHDRAWN = 1008
ACCESS_UNVERIFIABLE = 1011


class SocketAccessEndedError(Exception):
    """The connection may no longer receive anything."""


class SocketAccess:
    """One connection's access, confirmed again while the connection is open.

    ``still_allowed`` answers for everything the connection currently receives.
    A single ``False`` ends the connection: the client reconnects, is
    authorized for what remains, and refetches what it shows.
    """

    def __init__(
        self,
        websocket: WebSocket,
        still_allowed: Callable[[], Awaitable[bool]],
        *,
        confirmed_at: float,
    ) -> None:
        self._websocket = websocket
        self._still_allowed = still_allowed
        self._confirmed_at = confirmed_at
        self._lock = asyncio.Lock()
        self._ended = asyncio.Event()
        self._close_code: int | None = None

    async def send(self, message: dict[str, Any]) -> None:
        """Deliver one frame, or raise when the access behind it has ended.

        An answer that took longer than the bound to arrive proves nothing any
        more, so it ends the connection like a database that cannot answer.
        """
        await self._confirm(max_age=MAX_AGE_SECONDS)
        if not self._is_recent(MAX_AGE_SECONDS):
            self._end(ACCESS_UNVERIFIABLE)
        if self._ended.is_set():
            raise SocketAccessEndedError
        await self._websocket.send_json(message)

    async def admit(self, check: Callable[[], Awaitable[bool]]) -> bool:
        """Check one more entitlement, never interleaved with a confirmation.

        The caller adds what was granted before awaiting anything else, so the
        next confirmation covers it and the current one is older than its check.
        """
        async with self._lock:
            return await check()

    async def serve(self, conversation: Coroutine[Any, Any, None]) -> None:
        """Read from the client until it leaves or its access ends.

        The client is told before the tasks are collected: a check stuck in the
        database would otherwise hold the close back until it returned.
        """
        async with asyncio.TaskGroup() as tasks:
            reading = tasks.create_task(conversation)
            watching = tasks.create_task(self._watch())
            ending = tasks.create_task(self._ended.wait())
            await asyncio.wait(
                {reading, watching, ending}, return_when=asyncio.FIRST_COMPLETED
            )
            if self._close_code is not None:
                await self._close(self._close_code)
            for task in (reading, watching, ending):
                task.cancel()

    async def _watch(self) -> None:
        while not self._ended.is_set():
            try:
                async with asyncio.timeout(RECHECK_SECONDS):
                    await self._ended.wait()
            except TimeoutError:
                await self._confirm(max_age=0)

    async def _confirm(self, *, max_age: float) -> None:
        """Establish the access again unless a recent enough answer exists.

        A cancelled wait means the event bus gave up on this sink and will not
        call it again. The connection ends too, because one that stays open
        without its notices looks healthy to the client.
        """
        if self._is_recent(max_age):
            return
        try:
            async with self._lock:
                if self._ended.is_set() or self._is_recent(max_age):
                    return
                asked_at = time.monotonic()
                if await self._still_allowed():
                    self._confirmed_at = asked_at
                else:
                    self._end(ACCESS_WITHDRAWN)
        except SQLAlchemyError, OperationError:
            logger.exception("open connection access could not be confirmed")
            self._end(ACCESS_UNVERIFIABLE)
        except asyncio.CancelledError:
            self._end(ACCESS_UNVERIFIABLE)
            raise

    def _is_recent(self, max_age: float) -> bool:
        return time.monotonic() - self._confirmed_at < max_age

    def _end(self, close_code: int) -> None:
        if self._close_code is None:
            self._close_code = close_code
        self._ended.set()

    async def _close(self, code: int) -> None:
        states = (self._websocket.client_state, self._websocket.application_state)
        if states != (WebSocketState.CONNECTED, WebSocketState.CONNECTED):
            return
        try:
            await self._websocket.close(code=code)
        except WebSocketDisconnect:
            logger.debug("client left before its connection was closed")


async def until_disconnect(
    websocket: WebSocket, access: SocketAccess, printer_id: int
) -> None:
    """Discard what a printer's watcher sends, and tell it that the connection lives."""
    try:
        while True:
            try:
                async with asyncio.timeout(ALIVE_SECONDS):
                    await websocket.receive_text()
            except TimeoutError:
                await access.send({"type": "alive", "printer_id": printer_id})
    except WebSocketDisconnect, SocketAccessEndedError:
        return
