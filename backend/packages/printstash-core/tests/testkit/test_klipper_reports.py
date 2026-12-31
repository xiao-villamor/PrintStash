"""What Klipper and Moonraker say around a print, as published traces show it."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from printstash_core_testkit import mock_printer
from printstash_core_testkit.mock_printer import KlipperState, MockState, create_app

FILE = "part.gcode"
REASON = "Shutdown due to M112 command"
FIELDS = {
    "print_stats": ["state", "filename", "message"],
    "virtual_sdcard": ["progress"],
    "webhooks": ["state", "state_message"],
}


@pytest.fixture(autouse=True)
def _reports_soon(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mock_printer, "PUSH_INTERVAL_S", 0.01)


@pytest.fixture
def printing() -> Iterator[tuple[TestClient, MockState]]:
    app, state = create_app(total_seconds=600, print_seconds=600)
    state.start(FILE)
    state.advance(300)
    with TestClient(app) as client:
        yield client, state


def _subscribe(
    line: WebSocketTestSession, objects: dict[str, list[str]]
) -> dict[str, Any]:
    line.send_json(
        {"id": 1, "method": "printer.objects.subscribe", "params": {"objects": objects}}
    )
    return line.receive_json()["result"]["status"]


def _status(client: TestClient) -> dict[str, Any]:
    return client.get("/printer/objects/query").json()["result"]["status"]


def _newest_run(client: TestClient) -> dict[str, Any]:
    return client.get("/server/history/list").json()["result"]["jobs"][0]


class TestStatusReports:
    def test_carry_only_what_changed(self, printing) -> None:
        client, state = printing
        with client.websocket_connect("/websocket") as line:
            _subscribe(line, {"print_stats": ["state", "filename"]})
            state.pause()
            told = line.receive_json()

        assert told["method"] == "notify_status_update"
        assert told["params"][0] == {"print_stats": {"state": "paused"}}

    def test_answer_null_for_an_object_the_printer_lacks(self, printing) -> None:
        client, _state = printing
        asked = client.get("/printer/objects/query?heater_generic chamber=temperature")

        assert asked.json()["result"]["status"] == {
            "heater_generic chamber": {"temperature": None}
        }


class TestShutdown:
    def test_leaves_the_interrupted_print_paused(self, printing) -> None:
        client, state = printing
        state.shut_down(REASON)
        shown = _status(client)

        assert shown["webhooks"] == {"state": "shutdown", "state_message": REASON}
        assert shown["print_stats"]["state"] == "paused"
        assert shown["print_stats"]["filename"] == FILE

    def test_is_announced_with_the_end_of_the_history_job(self, printing) -> None:
        client, state = printing
        with client.websocket_connect("/websocket") as line:
            _subscribe(line, {"webhooks": ["state"]})
            client.post("/printer/emergency_stop")
            told = [line.receive_json() for _ in range(3)]

        assert [one["method"] for one in told] == [
            "notify_status_update",
            "notify_klippy_shutdown",
            "notify_history_changed",
        ]
        assert told[2]["params"][0]["job"]["status"] == "klippy_shutdown"

    @pytest.mark.parametrize(
        "command", ["start?filename=a", "pause", "resume", "cancel"]
    )
    def test_refuses_each_print_command(self, printing, command: str) -> None:
        client, state = printing
        state.shut_down(REASON)
        answer = client.post(f"/printer/print/{command}")

        assert answer.status_code == 400
        assert answer.json()["error"] == {"code": 400, "message": REASON}

    def test_is_visible_in_each_information_endpoint(self, printing) -> None:
        client, state = printing
        state.klipper_state = KlipperState.STARTUP
        printer = client.get("/printer/info").json()["result"]
        server = client.get("/server/info").json()["result"]

        assert (printer["state"], server["klippy_state"]) == ("startup", "startup")


class TestCancel:
    def test_drops_the_progress_but_keeps_the_file(self, printing) -> None:
        client, _state = printing
        client.post("/printer/print/cancel")
        shown = _status(client)

        assert shown["virtual_sdcard"]["progress"] == 0
        assert (shown["print_stats"]["state"], shown["print_stats"]["filename"]) == (
            "cancelled",
            FILE,
        )

    def test_never_shows_a_cancelled_print_when_its_macro_clears_the_file(self) -> None:
        app, state = create_app(print_seconds=600, cancel_clears_file=True)
        state.start(FILE)
        client = TestClient(app)
        client.post("/printer/print/cancel")
        shown = _status(client)["print_stats"]

        assert (shown["state"], shown["filename"]) == ("standby", "")
        assert _newest_run(client)["status"] == "cancelled"


class TestPause:
    def test_shows_the_pause_before_its_macro_answers(self) -> None:
        app, state = create_app(print_seconds=600, macro_seconds=0.3)
        state.start(FILE)
        with (
            TestClient(app) as client,
            client.websocket_connect("/websocket") as line,
        ):
            _subscribe(line, {"print_stats": ["state"]})
            assert client.portal is not None
            answer = client.portal.start_task_soon(_pause_over(app))
            told = line.receive_json()
            answered_first = answer.done()
            answer.result()

        assert told["params"][0] == {"print_stats": {"state": "paused"}}
        assert not answered_first


def _pause_over(app):
    async def press() -> int:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://printer"
        ) as http:
            return (await http.post("/printer/print/pause")).status_code

    return press


class TestHistoryJob:
    def test_starts_without_an_end(self, printing) -> None:
        run = _newest_run(printing[0])

        assert (run["status"], run["end_time"]) == ("in_progress", None)
        assert run["total_duration"] == run["filament_used"] == 0

    @pytest.mark.parametrize(
        ("crashed", "status", "total", "ended"),
        [(False, "server_exit", 300, True), (True, "interrupted", 0, False)],
        ids=["orderly stop", "crash"],
    )
    def test_ends_with_moonraker_while_klipper_goes_on(
        self, printing, crashed: bool, status: str, total: int, ended: bool
    ) -> None:
        client, state = printing
        with client.websocket_connect("/websocket") as line:
            _subscribe(line, FIELDS)
            state.restart_moonraker(crashed=crashed)
            with pytest.raises(WebSocketDisconnect):
                while True:
                    line.receive_json()
        shown = _status(client)["print_stats"]["state"]
        state.advance(600)
        run = _newest_run(client)

        assert shown == "printing"
        assert run["status"] == status
        assert round(run["total_duration"]) == total
        assert (run["end_time"] is not None) is ended
        assert _status(client)["print_stats"]["state"] == "complete"


class TestAnswers:
    def test_a_stored_file_is_not_wrapped_in_a_result(self) -> None:
        app, _state = create_app()
        sent = TestClient(app).post(
            "/server/files/upload", files={"file": (FILE, b"G28\n")}
        )

        assert sent.status_code == 201
        assert sent.json() == {
            "item": {"path": FILE, "root": "gcodes"},
            "print_started": False,
            "print_queued": False,
            "action": "create_file",
        }

    def test_a_missing_key_is_an_ordinary_error(self) -> None:
        app, _state = create_app(api_key="secret")
        refused = TestClient(app).get("/printer/info")

        assert refused.status_code == 401
        assert refused.json() == {"error": {"code": 401, "message": "Unauthorized"}}
