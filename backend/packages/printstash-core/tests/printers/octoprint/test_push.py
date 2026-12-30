"""OctoPrint's push channel.

Polling every two seconds misses OctoPrint's brief ``Cancelling`` state, so a
cancelled print looked like one that vanished and was recorded as a failure.
The push socket reports each state change as it happens and announces the
terminal print events, so the client follows it whenever OctoPrint offers it
and falls back to polling only where it does not.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from websockets.exceptions import InvalidHandshake

import printstash_core.printers.octoprint as octoprint_module
from printstash_core.printers.models import CHAMBER_SENSOR, OctoPrintConfig
from printstash_core.printers.octoprint import OctoPrintClient

API_KEY = "key-123"
BASE_URL = "http://push.octopi.local"


@pytest.fixture(autouse=True)
def _forget_push_backoff() -> None:
    octoprint_module._PUSH_UNAVAILABLE_UNTIL.clear()


# A socket that stays silent until the receive timeout.
_QUIET = object()


class _FakeSocket:
    def __init__(self, messages: list[object], stop: asyncio.Event) -> None:
        self.sent: list[dict[str, Any]] = []
        self._messages = list(messages)
        self._stop = stop

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def recv(self) -> str:
        if not self._messages:
            self._stop.set()
            return json.dumps({"connected": {}})
        message = self._messages.pop(0)
        if message is _QUIET:
            await asyncio.sleep(3600)
        if isinstance(message, BaseException):
            raise message
        return message if isinstance(message, str) else json.dumps(message)


def _connector(socket: _FakeSocket, urls: list[str]):
    class Context:
        async def __aenter__(self) -> _FakeSocket:
            return socket

        async def __aexit__(self, *_args: object) -> None:
            return None

    def connect(url: str, **_kwargs: Any) -> Context:
        urls.append(url)
        return Context()

    return connect


def _http(login: dict[str, Any] | int = 200, **by_path: Any):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/login":
            assert request.headers["X-Api-Key"] == API_KEY
            if isinstance(login, int):
                return httpx.Response(login)
            return httpx.Response(200, json=login)
        body = by_path.get(request.url.path)
        return httpx.Response(200, json=body if body is not None else {})

    return httpx.MockTransport(handler)


def _client(transport: httpx.MockTransport, connector: Any = None) -> OctoPrintClient:
    return OctoPrintClient(
        OctoPrintConfig(BASE_URL, API_KEY),
        transport=transport,
        websocket_connector=connector,
    )


def _current(flags: dict[str, bool], completion: float, **extra: Any) -> dict:
    return {
        "current": {
            "state": {"text": "x", "flags": flags},
            "job": {"file": {"name": "cube.gcode"}},
            "progress": {"completion": completion, "printTime": 60},
            "temps": [],
            **extra,
        }
    }


class TestPush:
    @pytest.mark.asyncio
    async def test_reports_push_estimates(self) -> None:
        stop = asyncio.Event()
        active = {"printing": True}
        history = _current(active, 10, progress={"completion": 10, "printTimeLeft": 61})
        socket = _FakeSocket(
            [
                {"history": history["current"]},
                _current(active, 20, progress={"printTimeLeft": 0}),
                _current(active, 25),
                _current(active, 30, progress={"printTimeLeft": "bad"}),
                _current({"paused": True}, 30, progress={"printTimeLeft": 60}),
                _current(
                    {**active, "cancelling": True}, 30, progress={"printTimeLeft": 60}
                ),
            ],
            stop,
        )
        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)

        client = _client(_http({"name": "u", "session": "s"}), _connector(socket, []))
        await client.subscribe_status(on_status, stop_event=stop)

        assert [status["print_stats"]["remaining_minutes"] for status in received] == [
            2,
            0,
            None,
            None,
            1,
            None,
        ]

    @pytest.mark.asyncio
    async def test_reports_each_state_change_over_an_authenticated_socket(self) -> None:
        stop = asyncio.Event()
        socket = _FakeSocket(
            [
                _current({"printing": True}, 40.0),
                _current({"printing": True, "cancelling": True}, 40.0),
                {
                    "event": {
                        "type": "PrintCancelled",
                        "payload": {"name": "cube.gcode"},
                    }
                },
            ],
            stop,
        )
        urls: list[str] = []
        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)

        client = _client(
            _http({"name": "printstash", "session": "s-1"}), _connector(socket, urls)
        )
        await client.subscribe_status(on_status, stop_event=stop)

        assert urls == ["ws://push.octopi.local/sockjs/websocket"]
        assert socket.sent == [{"auth": "printstash:s-1"}]
        states = [status["print_stats"]["state"] for status in received]
        assert states == ["printing", "cancelling", "cancelled"]
        # A push without a temperature reading does not blank the heaters.
        assert "heater_bed" not in received[0]
        assert received[2] == {
            "print_stats": {
                "state": "cancelled",
                "filename": "cube.gcode",
                "message": "",
                "remaining_minutes": None,
            }
        }

    @pytest.mark.parametrize(
        ("event", "state"),
        [
            ({"type": "PrintDone", "payload": {"name": "a.gcode"}}, "complete"),
            ({"type": "PrintCancelled", "payload": {"path": "a.gcode"}}, "cancelled"),
            (
                {
                    "type": "PrintFailed",
                    "payload": {"name": "a.gcode", "reason": "cancelled"},
                },
                "cancelled",
            ),
            (
                {
                    "type": "PrintFailed",
                    "payload": {"name": "a.gcode", "reason": "error"},
                },
                "error",
            ),
        ],
    )
    def test_terminal_events_name_their_outcome(
        self, event: dict[str, Any], state: str
    ) -> None:
        assert OctoPrintClient._event_status(event) == {
            "print_stats": {
                "state": state,
                "filename": "a.gcode",
                "message": "",
                "remaining_minutes": None,
            }
        }

    def test_a_terminal_event_names_the_folder_of_its_file(self) -> None:
        payload = {"name": "a.gcode", "path": "parts/a.gcode", "origin": "local"}

        status = OctoPrintClient._event_status(
            {"type": "PrintDone", "payload": payload}
        )

        assert status is not None
        assert status["print_stats"]["filename"] == "parts/a.gcode"

    @pytest.mark.parametrize(
        "event",
        [
            {"type": "PrintStarted", "payload": {"name": "a.gcode"}},
            {"type": "PrintDone", "payload": {}},
            {"type": "PrintDone", "payload": "not a mapping"},
        ],
    )
    def test_other_events_report_nothing(self, event: dict[str, Any]) -> None:
        assert OctoPrintClient._event_status(event) is None

    @pytest.mark.asyncio
    async def test_reports_temperatures_a_push_carries(self) -> None:
        stop = asyncio.Event()
        socket = _FakeSocket(
            [
                _current(
                    {"printing": True},
                    10.0,
                    temps=[
                        {
                            "bed": {"actual": 50, "target": 60},
                            "chamber": {"actual": 25},
                        },
                        {
                            "bed": {"actual": 59, "target": 60},
                            "tool0": {"actual": 210, "target": 215},
                            "chamber": {"actual": 32, "target": 0},
                        },
                    ],
                )
            ],
            stop,
        )
        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)

        client = _client(_http({"name": "u", "session": "s"}), _connector(socket, []))
        await client.subscribe_status(on_status, stop_event=stop)

        assert received[0]["heater_bed"] == {"temperature": 59, "target": 60}
        assert received[0]["extruder"] == {"temperature": 210, "target": 215}
        assert received[0][CHAMBER_SENSOR] == {"temperature": 32, "target": 0}

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            pytest.param(
                {"temps": [{"chamber": {"actual": 0}}]},
                {CHAMBER_SENSOR: {"temperature": 0}},
                id="chamber",
            ),
            pytest.param(
                {"temps": [{"bed": {"target": 60}}]},
                {"heater_bed": {"target": 60}},
                id="bed",
            ),
            pytest.param(
                {"state": {"flags": {"printing": True}}},
                {"print_stats": {"state": "printing"}},
                id="state",
            ),
            pytest.param(
                {"progress": {"completion": 25}},
                {"virtual_sdcard": {"progress": 0.25}},
                id="progress",
            ),
            pytest.param(
                {"state": {"flags": {"printing": True}}, "progress": {"completion": 0}},
                {
                    "print_stats": {"state": "printing"},
                    "virtual_sdcard": {"progress": 0},
                },
                id="progress-without-job",
            ),
        ],
    )
    def test_preserves_unrelated_fields_on_partial_push(
        self, payload: dict[str, Any], expected: dict[str, Any]
    ) -> None:
        assert OctoPrintClient._push_status(payload) == expected

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param({"job": {"file": {"name": "new.gcode"}}}, id="file"),
            pytest.param({"progress": {"printTimeLeft": None}}, id="unknown"),
            pytest.param({"state": {"flags": {"printing": False}}}, id="idle"),
        ],
    )
    def test_invalidates_an_estimate_on_a_partial_reset(
        self, payload: dict[str, Any]
    ) -> None:
        status = OctoPrintClient._push_status(payload)

        assert status["print_stats"]["remaining_minutes"] is None

    @pytest.mark.parametrize(
        "temps",
        [
            pytest.param("bad", id="wrong-list"),
            pytest.param([None], id="wrong-sample"),
            pytest.param([{"chamber": []}], id="wrong-chamber"),
            pytest.param([{"chamber": {"actual": True}}], id="bad-reading"),
        ],
    )
    def test_ignores_malformed_push_temperatures(self, temps: object) -> None:
        status = OctoPrintClient._push_status({"temps": temps})

        assert status == {}

    @pytest.mark.asyncio
    async def test_a_server_without_push_is_polled_without_retrying_at_once(
        self,
    ) -> None:
        stop = asyncio.Event()
        stop.set()
        logins: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/login":
                logins.append(request.url.path)
                return httpx.Response(404)
            if request.url.path == "/api/printer":
                return httpx.Response(
                    200,
                    json={"state": {"text": "Printing", "flags": {"printing": True}}},
                )
            return httpx.Response(
                200, json={"job": {"file": {"name": "cube.gcode"}}, "progress": {}}
            )

        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)

        transport = httpx.MockTransport(handler)
        await _client(transport).subscribe_status(on_status, stop_event=stop)
        await _client(transport).subscribe_status(on_status, stop_event=stop)

        assert [status["print_stats"]["state"] for status in received] == [
            "printing",
            "printing",
        ]
        # The second subscription does not retry push straight away.
        assert logins == ["/api/login"]

    @pytest.mark.asyncio
    async def test_a_refused_socket_handshake_falls_back_to_polling(self) -> None:
        stop = asyncio.Event()
        stop.set()

        def refuse(_url: str, **_kwargs: Any):
            raise InvalidHandshake("404 from proxy")

        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)

        client = _client(
            _http(
                {"name": "u", "session": "s"},
                **{"/api/printer": {"state": {"flags": {}}}, "/api/job": {}},
            ),
            refuse,
        )
        await client.subscribe_status(on_status, stop_event=stop)

        assert [status["print_stats"]["state"] for status in received] == ["standby"]

    @pytest.mark.asyncio
    async def test_an_authentication_failure_is_not_hidden_by_polling(self) -> None:
        with pytest.raises(octoprint_module.OctoPrintError) as raised:
            await _client(_http(401)).subscribe_status(_ignore, stop_event=None)

        assert raised.value.code == "provider_authentication_failed"

    @pytest.mark.asyncio
    async def test_polls_once_when_the_socket_stays_quiet(self, monkeypatch) -> None:
        monkeypatch.setattr(octoprint_module, "_PUSH_RECEIVE_TIMEOUT", 0.01)
        stop = asyncio.Event()
        socket = _FakeSocket([_QUIET], stop)
        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)

        client = _client(
            _http(
                {"name": "u", "session": "s"},
                **{
                    "/api/printer": {"state": {"flags": {"printing": True}}},
                    "/api/job": {"job": {"file": {"name": "cube.gcode"}}},
                },
            ),
            _connector(socket, []),
        )
        await client.subscribe_status(on_status, stop_event=stop)

        assert received[0]["print_stats"]["state"] == "printing"

    @pytest.mark.asyncio
    async def test_skips_messages_it_cannot_read(self) -> None:
        stop = asyncio.Event()
        socket = _FakeSocket(
            [
                "not json",
                [1, 2],
                {"current": {"temps": [None]}},
                {"event": {"type": "PrintStarted", "payload": {"name": "a.gcode"}}},
                _current({"printing": True}, 5.0),
            ],
            stop,
        )
        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)

        client = _client(_http({"name": "u", "session": "s"}), _connector(socket, []))
        await client.subscribe_status(on_status, stop_event=stop)

        assert [status["print_stats"]["state"] for status in received] == ["printing"]

    @pytest.mark.asyncio
    async def test_ends_the_subscription_when_the_session_expires(self) -> None:
        # The caller subscribes again, which logs in afresh.
        socket = _FakeSocket([{"reauthRequired": {"reason": "stale"}}], asyncio.Event())
        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)

        client = _client(_http({"name": "u", "session": "s"}), _connector(socket, []))
        await client.subscribe_status(on_status, stop_event=asyncio.Event())

        assert received == []

    @pytest.mark.asyncio
    async def test_a_dropped_socket_is_a_provider_error(self) -> None:
        socket = _FakeSocket([ConnectionResetError("reset")], asyncio.Event())
        client = _client(_http({"name": "u", "session": "s"}), _connector(socket, []))

        with pytest.raises(octoprint_module.OctoPrintError, match="push disconnected"):
            await client.subscribe_status(_ignore, stop_event=asyncio.Event())

    @pytest.mark.parametrize(
        ("base_url", "push_url"),
        [
            ("https://octopi.example", "wss://octopi.example/sockjs/websocket"),
            ("octopi.local", "octopi.local/sockjs/websocket"),
        ],
    )
    def test_derives_the_socket_address(self, base_url: str, push_url: str) -> None:
        client = OctoPrintClient(OctoPrintConfig(base_url, API_KEY))

        assert client._push_url() == push_url

    def test_the_default_connector_connects_only_when_entered(self) -> None:
        connection = octoprint_module._default_websocket_connector(
            "ws://octopi.invalid/sockjs/websocket"
        )

        assert hasattr(connection, "__aenter__")


async def _ignore(_status: dict[str, Any]) -> None:
    return None
