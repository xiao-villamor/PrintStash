"""The emulated Creality printer waits for a heartbeat answer by its own patience.

A loaded machine can hold a correct answer for longer than the time between two
heartbeats. An emulator that hung up on it would fail the monitor under test for the
speed of the machine, and one that never hung up would accept a monitor that is silent.
"""

import asyncio
import time

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession
from starlette.types import Message, Receive, Scope, Send
from starlette.websockets import WebSocketDisconnect

from printstash_core_testkit.mock_creality import create_app


def _until_heartbeat(socket: WebSocketTestSession) -> None:
    while socket.receive_json() != {"ModeCode": "heart_beat"}:
        pass


class TestHeartbeatPatience:
    def test_a_late_answer_keeps_the_connection(self) -> None:
        emulator, device = create_app()
        device.heartbeat_seconds = 0.01

        with TestClient(emulator).websocket_connect("/") as socket:
            _until_heartbeat(socket)
            time.sleep(0.2)
            socket.send_text("ok")
            _until_heartbeat(socket)

        assert (device.heartbeats_answered, device.dropped) == (1, 0)

    def test_keeps_an_answer_in_flight_during_a_broadcast(self) -> None:
        emulator, device = create_app()
        device.heartbeat_seconds = 0.01
        update = '{"connectionCount": 2}'

        async def hold_reply(scope: Scope, receive: Receive, send: Send) -> None:
            sent = asyncio.Event()

            async def read() -> Message:
                message = await receive()
                if message.get("text") == "ok":
                    device.broadcasts.append(update)
                    await asyncio.wait_for(
                        sent.wait(), device.heartbeat_patience_seconds
                    )
                return message

            async def write(message: Message) -> None:
                await send(message)
                if message.get("text") == update:
                    sent.set()

            await emulator(scope, read, write)

        with TestClient(hold_reply).websocket_connect("/") as socket:
            _until_heartbeat(socket)
            socket.send_text("ok")
            _until_heartbeat(socket)

        assert (device.heartbeats_answered, device.dropped) == (1, 0)

    def test_a_silent_client_loses_its_connection(self) -> None:
        emulator, device = create_app()
        device.heartbeat_seconds = 0.01
        device.heartbeat_patience_seconds = 0.1

        with TestClient(emulator).websocket_connect("/") as socket:
            _until_heartbeat(socket)
            with pytest.raises(WebSocketDisconnect):
                _until_heartbeat(socket)

        assert device.dropped == 1
