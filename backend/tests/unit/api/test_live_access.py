"""How old an answer about access may be, on a clock the test controls.

The bound is a promise about time since a revocation, so it has to hold when
the database is slow: that is when an answer describes the past. The sockets
themselves are covered in ``tests/integration/api/test_live_access.py``.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable, Coroutine
from types import SimpleNamespace
from typing import Any, cast

import pytest
from starlette.websockets import WebSocket, WebSocketState

from app.api import live_access
from app.api.live_access import (
    ACCESS_UNVERIFIABLE,
    MAX_AGE_SECONDS,
    SocketAccess,
    SocketAccessEndedError,
)
from tests._bounds import happens

FRAME = {"type": "notice"}


def on_a_loop(test: Callable[..., Coroutine[Any, Any, None]]) -> Callable[..., None]:
    @functools.wraps(test)
    def run(*args: Any, **kwargs: Any) -> None:
        asyncio.run(test(*args, **kwargs))

    return run


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


class RecordingSocket:
    client_state = WebSocketState.CONNECTED
    application_state = WebSocketState.CONNECTED

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.closed = asyncio.Event()
        self.code: int | None = None

    async def send_json(self, message: dict[str, Any]) -> None:
        self.sent.append(message)

    async def close(self, code: int) -> None:
        self.code = code
        self.closed.set()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(live_access, "time", SimpleNamespace(monotonic=clock.monotonic))
    return clock


def _access(
    socket: RecordingSocket, still_allowed, confirmed_at: float
) -> SocketAccess:
    return SocketAccess(
        cast(WebSocket, socket), still_allowed, confirmed_at=confirmed_at
    )


class TestSend:
    @on_a_loop
    async def test_the_age_of_an_answer_starts_when_it_was_asked(
        self, clock: Clock
    ) -> None:
        asked: list[float] = []

        async def slowly() -> bool:
            asked.append(clock.now)
            clock.now += MAX_AGE_SECONDS - 1
            return True

        socket = RecordingSocket()
        access = _access(socket, slowly, clock.now - MAX_AGE_SECONDS)
        await access.send(FRAME)
        clock.now += 2

        await access.send(FRAME)

        assert len(asked) == 2
        assert socket.sent == [FRAME, FRAME]

    @on_a_loop
    async def test_an_answer_that_arrives_too_late_sends_nothing(
        self, clock: Clock
    ) -> None:
        async def too_slowly() -> bool:
            clock.now += MAX_AGE_SECONDS
            return True

        socket = RecordingSocket()
        access = _access(socket, too_slowly, clock.now - MAX_AGE_SECONDS)

        with pytest.raises(SocketAccessEndedError):
            await access.send(FRAME)

        assert socket.sent == []


class TestServe:
    @on_a_loop
    async def test_closes_while_a_check_is_still_stuck(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The bus abandons a frame whose check stalls; the client must know."""
        monkeypatch.setattr(live_access, "RECHECK_SECONDS", 60.0)
        release = asyncio.Event()

        async def stuck() -> bool:
            await asyncio.shield(release.wait())
            return True

        socket = RecordingSocket()
        access = _access(socket, stuck, confirmed_at=float("-inf"))
        serving = asyncio.create_task(access.serve(cast(Any, asyncio.sleep(3600))))
        frame = asyncio.create_task(access.send(FRAME))
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        frame.cancel()

        async with asyncio.timeout(1):
            await socket.closed.wait()
            await serving
        assert socket.code == ACCESS_UNVERIFIABLE
        assert socket.sent == []


class TestAdmit:
    @on_a_loop
    async def test_waits_for_a_confirmation_in_progress(self) -> None:
        """An entitlement added midway would not be covered by that answer."""
        answering, release = asyncio.Event(), asyncio.Event()
        order: list[str] = []

        async def confirm() -> bool:
            answering.set()
            await release.wait()
            order.append("confirmed")
            return True

        async def check() -> bool:
            order.append("admitted")
            return True

        access = _access(RecordingSocket(), confirm, confirmed_at=float("-inf"))
        frame = asyncio.create_task(access.send(FRAME))
        await happens(answering, "the frame to ask for a confirmation")
        admitting = asyncio.create_task(access.admit(check))
        await asyncio.sleep(0)
        release.set()

        await asyncio.gather(frame, admitting)

        assert order == ["confirmed", "admitted"]
