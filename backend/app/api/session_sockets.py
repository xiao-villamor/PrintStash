"""Hang up a WebSocket once the session that opened it has ended.

A socket proves who it is when it connects and never again, so ending every
session has to reach the ones already open.
"""

from typing import Any

from fastapi import WebSocket, status

from app.modules.work.events import SESSIONS_CLOSED
from app.runtime.realtime import MessageSink


def hang_up(websocket: WebSocket) -> MessageSink:
    """A sink that closes ``websocket`` and ignores every other notice."""

    async def on_notice(notice: dict[str, Any]) -> None:
        if notice.get("type") == SESSIONS_CLOSED:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)

    return on_notice
