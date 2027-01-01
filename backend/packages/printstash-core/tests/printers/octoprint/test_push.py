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


def _event(kind: str) -> dict[str, Any]:
    return {"event": {"type": kind, "payload": {"name": "cube.gcode"}}}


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

    async def _states(self, *messages: dict[str, Any]) -> list[tuple[str, str]]:
        stop = asyncio.Event()
        received: list[tuple[str, str]] = []

        async def on_status(status: dict[str, Any]) -> None:
            stats = status["print_stats"]
            received.append((stats["state"], stats["filename"]))

        client = _client(
            _http({"name": "u", "session": "s"}),
            _connector(_FakeSocket(list(messages), stop), []),
        )
        await client.subscribe_status(on_status, stop_event=stop)
        return received

    @pytest.mark.parametrize(
        "flags",
        [
            pytest.param({"printing": True, "finishing": True}, id="flagged"),
            pytest.param({"printing": True}, id="without-the-flag"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_print_that_is_done_does_not_print_again_while_it_finishes(
        self, flags: dict[str, bool]
    ) -> None:
        states = await self._states(
            _current({"printing": True}, 99.0),
            _event("PrintDone"),
            _current(flags, 100.0),
            _current(flags, 100.0),
            _current({"operational": True}, 100.0),
        )

        assert states == [
            ("printing", "cube.gcode"),
            *[("complete", "cube.gcode")] * 4,
        ]

    @pytest.mark.asyncio
    async def test_a_print_that_is_done_has_no_time_left(self) -> None:
        stop = asyncio.Event()
        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)

        finishing = _current(
            {"printing": True},
            100.0,
            progress={"completion": 100.0, "printTimeLeft": 60},
            temps=[{"bed": {"actual": 59, "target": 60}}],
        )
        socket = _FakeSocket([_event("PrintDone"), finishing], stop)
        client = _client(_http({"name": "u", "session": "s"}), _connector(socket, []))
        await client.subscribe_status(on_status, stop_event=stop)

        assert received[1]["print_stats"]["remaining_minutes"] is None
        assert received[1]["heater_bed"] == {"temperature": 59, "target": 60}

    @pytest.mark.parametrize(
        "between",
        [
            pytest.param([{"PrintStarted": "cube.gcode"}], id="announced"),
            pytest.param([{"operational": True}], id="idle-between"),
        ],
    )
    @pytest.mark.asyncio
    async def test_the_same_file_started_again_prints(
        self, between: list[dict[str, Any]]
    ) -> None:
        messages = [
            _event("PrintStarted") if "PrintStarted" in step else _current(step, 100.0)
            for step in between
        ]

        states = await self._states(
            _current({"printing": True}, 99.0),
            _event("PrintDone"),
            _current({"printing": True, "finishing": True}, 100.0),
            *messages,
            _current({"printing": True}, 0.0),
        )

        assert states[-1] == ("printing", "cube.gcode")

    @pytest.mark.parametrize(
        ("flags", "filename", "state"),
        [
            pytest.param({"printing": True}, "other.gcode", "printing", id="other"),
            pytest.param({"paused": True}, "cube.gcode", "paused", id="paused"),
        ],
    )
    @pytest.mark.asyncio
    async def test_what_a_finishing_print_cannot_show_is_another_print(
        self, flags: dict[str, bool], filename: str, state: str
    ) -> None:
        frame = _current(flags, 0.0, job={"file": {"name": filename}})

        states = await self._states(_event("PrintDone"), frame, frame)

        assert states[1:] == [(state, filename)] * 2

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


FINISHING = {"operational": True, "printing": True, "finishing": True}


class TestFinishing:
    """A connection that opens during ``Finishing`` never hears ``PrintDone``.

    OctoPrint enters that state only from the end of a file, so its flag alone tells
    that the print ended. The printer still moves, so it is not free either.
    """

    @staticmethod
    async def _followed(client: OctoPrintClient, stop: asyncio.Event) -> list[Any]:
        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status["print_stats"])

        await client.subscribe_status(on_status, stop_event=stop)
        return received

    @pytest.fixture
    def polled(self):
        def build(flags: dict[str, bool], completion: float = 100.0) -> OctoPrintClient:
            shown = _current(flags, completion, progress={"completion": completion})
            return _client(
                _http(
                    404,
                    **{
                        "/api/printer": {"state": shown["current"]["state"]},
                        "/api/job": {
                            key: shown["current"][key] for key in ("job", "progress")
                        },
                    },
                )
            )

        return build

    async def _pushed(self, *messages: object) -> list[dict[str, Any]]:
        stop = asyncio.Event()
        socket = _FakeSocket(list(messages), stop)
        client = _client(_http({"name": "u", "session": "s"}), _connector(socket, []))
        return await self._followed(client, stop)

    @pytest.mark.asyncio
    async def test_a_new_socket_hears_the_end(self) -> None:
        frame = _current(
            FINISHING, 100.0, progress={"completion": 100.0, "printTimeLeft": 0}
        )

        received = await self._pushed({"history": frame["current"]}, frame)

        assert [
            (stats["state"], stats["filename"], stats["remaining_minutes"])
            for stats in received
        ] == [("complete", "cube.gcode", None)] * 2

    @pytest.mark.asyncio
    async def test_a_poll_hears_the_end(self, polled) -> None:
        stop = asyncio.Event()
        received: list[str] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status["print_stats"]["state"])
            stop.set()

        await polled(FINISHING).subscribe_status(on_status, stop_event=stop)

        assert received == ["complete"]

    @pytest.mark.asyncio
    async def test_a_status_query_says_the_printer_is_occupied(self, polled) -> None:
        status = await polled(FINISHING).query_status()

        assert status["result"]["status"]["print_stats"]["state"] == "busy"

    @pytest.mark.parametrize(
        ("flags", "state"),
        [
            pytest.param({"printing": True}, "printing", id="full-without-the-flag"),
            pytest.param({"finishing": True}, "complete", id="flag-of-an-idle-printer"),
            pytest.param({**FINISHING, "cancelling": True}, "cancelling", id="cancel"),
            pytest.param({**FINISHING, "paused": True}, "paused", id="paused"),
            pytest.param(
                {"finishing": True, "closedOrError": True, "error": True},
                "error",
                id="connection-error",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_no_other_state_is_taken_for_the_end(
        self, polled, flags: dict[str, bool], state: str
    ) -> None:
        status = await polled(flags).query_status()

        assert status["result"]["status"]["print_stats"]["state"] == state

    @pytest.mark.parametrize(
        "between",
        [
            pytest.param([_event("PrintStarted")], id="announced"),
            pytest.param([_current({"operational": True}, 100.0)], id="idle-between"),
            pytest.param([], id="flag-gone"),
        ],
    )
    @pytest.mark.asyncio
    async def test_the_same_file_started_after_it_prints(
        self, between: list[dict[str, Any]]
    ) -> None:
        received = await self._pushed(
            _current(FINISHING, 100.0), *between, _current({"printing": True}, 0.0)
        )

        assert received[0]["state"] == "complete"
        assert received[-1]["state"] == "printing"

    @pytest.mark.asyncio
    async def test_a_cancel_while_it_finishes_is_still_told(self) -> None:
        received = await self._pushed(
            _current(FINISHING, 100.0),
            _current({"printing": True, "cancelling": True}, 100.0),
        )

        assert [stats["state"] for stats in received] == ["complete", "cancelling"]
