"""Waits that fail, naming what they waited for, instead of hanging.

A test that waits for something the product must do hangs for ever once the
product stops doing it, and CI then ends the whole job without naming the test.
Two layers stop that. The helpers here bound the wait itself, so the failure says
what never happened. Whatever still hangs meets the limit for every test
(``faulthandler_timeout`` in ``pyproject.toml``), which prints the stacks and ends
the process; ``tests/README.md`` explains how its value was chosen.
"""

from __future__ import annotations

import asyncio
import faulthandler
import sys
import threading
import time
from collections.abc import Callable, Generator
from concurrent.futures import Future
from typing import Any

import anyio
import pytest
from starlette.testclient import WebSocketTestSession
from starlette.types import Message
from starlette.websockets import WebSocketDisconnect

SOCKET_SECONDS = 15.0
"""Three times the longest a revoked socket may stay open (``MAX_AGE_SECONDS``)."""

EVENT_SECONDS = 5.0


def within[Result](
    seconds: float, expectation: str, call: Callable[[], Result]
) -> Result:
    """Return what a blocking ``call`` returns, or fail once ``seconds`` have passed.

    For calls that offer no timeout of their own: a pipe read, a worker's ``wait``.
    It runs on a daemon thread without the caller's context variables, and a call
    that never returns is abandoned there.
    """
    outcome: Future[Result] = Future()

    def run() -> None:
        try:
            outcome.set_result(call())
        except BaseException as error:
            outcome.set_exception(error)

    threading.Thread(target=run, name=f"within: {expectation}", daemon=True).start()
    try:
        return outcome.result(timeout=seconds)
    except TimeoutError:
        if outcome.done():
            raise
    pytest.fail(f"still waiting for {expectation} after {seconds:g} s")


async def happens(event: asyncio.Event, expectation: str) -> None:
    """Wait for ``event``, or fail naming what should have set it."""
    try:
        async with asyncio.timeout(EVENT_SECONDS):
            await event.wait()
            return
    except TimeoutError:
        pass
    pytest.fail(f"still waiting for {expectation} after {EVENT_SECONDS:g} s")


@pytest.fixture(autouse=True)
def bounded_websocket_receive(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail a test whose WebSocket stays open without sending anything.

    Starlette's test session blocks its thread until the application sends, so a
    connection that should have been closed and was not is an endless wait.
    """

    async def next_message(session: WebSocketTestSession) -> Message:
        with anyio.fail_after(SOCKET_SECONDS):
            return await session._send_rx.receive()

    def receive(session: WebSocketTestSession) -> Message:
        try:
            return session.portal.call(next_message, session)
        except TimeoutError:
            pass
        pytest.fail(
            f"socket {session.scope['path']} still open and silent after "
            f"{SOCKET_SECONDS:g} s: expected a message or the server closing it"
        )

    monkeypatch.setattr(WebSocketTestSession, "receive", receive)


def received_until_closed(session: WebSocketTestSession) -> tuple[list[Any], int]:
    """Every message until the server closes the socket, with the close code."""
    received: list[Any] = []
    deadline = time.monotonic() + SOCKET_SECONDS
    while time.monotonic() < deadline:
        try:
            received.append(session.receive_json())
        except WebSocketDisconnect as closed:
            return received, closed.code
    pytest.fail(
        f"socket {session.scope['path']} still open after {SOCKET_SECONDS:g} s and "
        f"{len(received)} messages: expected the server to close it"
    )


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item: pytest.Item) -> Generator[None]:
    """Give teardown the limit again after a failure.

    pytest cancels its timer when a test fails, so a fixture that then hangs on
    what the failure left behind would hang for ever. pytest cancels this one too,
    when the test's protocol ends.
    """
    seconds = float(item.config.getini("faulthandler_timeout") or 0)
    if seconds > 0:
        assert sys.__stderr__ is not None
        faulthandler.dump_traceback_later(
            seconds,
            exit=item.config.getini("faulthandler_exit_on_timeout"),
            file=sys.__stderr__,
        )
    return (yield)
