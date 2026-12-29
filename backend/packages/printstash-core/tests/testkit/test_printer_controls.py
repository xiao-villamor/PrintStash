"""Somebody at the emulated machine can act on it, and sees what it received.

The explorer blames PrintStash for each command that nobody asked for. A receipt that is
missing, or that names other bytes than the printer held, would hide a wrong print or
invent one.
"""

from __future__ import annotations

from hashlib import sha256
from typing import Any

import pytest
from fastapi.testclient import TestClient

from printstash_core_testkit.mock_printer import create_app

BYTES = b"G28\n"
SHA256 = sha256(BYTES).hexdigest()


@pytest.fixture
def printer() -> TestClient:
    app, _ = create_app(total_seconds=600, print_seconds=600, controls=True)
    return TestClient(app)


def _upload(printer: TestClient, content: bytes = BYTES) -> None:
    printer.post("/server/files/upload", files={"file": ("part.gcode", content)})


def _start(printer: TestClient) -> int:
    return printer.post("/printer/print/start?filename=part.gcode").status_code


def _received(printer: TestClient) -> list[tuple[str, str]]:
    received = printer.get("/emulator/seen").json()["received"]
    return [(one["command"], one["sha256"]) for one in received]


def _history(printer: TestClient) -> list[tuple[str, float]]:
    jobs = printer.get("/server/history/list").json()["result"]["jobs"]
    return [(job["status"], round(job["total_duration"])) for job in jobs]


def _status(printer: TestClient) -> dict[str, Any]:
    return printer.get("/printer/objects/query").json()["result"]["status"]


def _objects(printer: TestClient) -> dict[str, Any]:
    return _status(printer)["exclude_object"]


class TestReceipts:
    def test_names_the_bytes_that_a_start_printed(self, printer: TestClient) -> None:
        _upload(printer)
        _start(printer)
        printer.post("/emulator/finish")
        _upload(printer, b"G1\n")

        assert _received(printer) == [
            ("upload", SHA256),
            ("start", SHA256),
            ("upload", sha256(b"G1\n").hexdigest()),
        ]

    @pytest.mark.parametrize("command", ["pause", "resume", "cancel"])
    def test_lists_each_order(self, printer: TestClient, command: str) -> None:
        printer.post(f"/printer/print/{command}")

        assert _received(printer) == [(command, "")]

    def test_leaves_out_what_is_done_at_the_machine(self, printer: TestClient) -> None:
        printer.post("/emulator/start?filename=part.gcode")
        printer.post("/emulator/cancel")

        assert _received(printer) == []

    def test_tells_a_refused_start_from_one_that_prints(
        self, printer: TestClient
    ) -> None:
        _upload(printer)
        answers = [_start(printer), _start(printer)]

        assert answers == [200, 400]
        assert [command for command, _ in _received(printer)] == [
            "upload",
            "start",
            "refused start",
        ]

    @pytest.mark.parametrize("paused", [False, True])
    def test_keeps_the_file_that_it_prints(
        self, printer: TestClient, paused: bool
    ) -> None:
        _upload(printer)
        _start(printer)
        if paused:
            printer.post("/emulator/pause")
        sent = printer.post(
            "/server/files/upload", files={"file": ("part.gcode", b"G1\n")}
        )
        deleted = printer.delete("/server/files/gcodes/part.gcode")

        assert (sent.status_code, deleted.status_code) == (403, 403)
        assert _received(printer)[2:] == [
            ("refused upload", SHA256),
            ("refused delete", SHA256),
        ]

    def test_takes_another_file_while_it_prints(self, printer: TestClient) -> None:
        _upload(printer)
        _start(printer)
        sent = printer.post(
            "/server/files/upload", files={"file": ("other.gcode", BYTES)}
        )

        assert sent.status_code == 200


class TestMachine:
    @pytest.mark.parametrize(
        ("does", "status", "seconds"),
        [
            ("finish", "completed", 600),
            ("fail", "error", 60),
            ("cancel", "cancelled", 60),
        ],
    )
    def test_ends_a_print_without_waiting(
        self, printer: TestClient, does: str, status: str, seconds: int
    ) -> None:
        _upload(printer)
        _start(printer)
        printer.post("/emulator/advance?seconds=60")
        printer.post(f"/emulator/{does}")

        assert _history(printer) == [(status, seconds)]

    def test_clears_a_failed_print_from_its_screen(self, printer: TestClient) -> None:
        _upload(printer)
        _start(printer)
        failed = printer.post("/emulator/fail").json()["state"]

        assert (failed, printer.post("/emulator/clear").json()["state"]) == (
            "error",
            "standby",
        )

    def test_starts_another_file_while_paused(self, printer: TestClient) -> None:
        _upload(printer)
        _start(printer)
        printer.post("/emulator/pause")

        assert _start(printer) == 200
        assert [status for status, _ in _history(printer)] == ["cancelled"]

    def test_tells_the_time_of_printing_from_the_whole(
        self, printer: TestClient
    ) -> None:
        _upload(printer)
        _start(printer)
        printer.post("/emulator/finish")
        [run] = printer.get("/server/history/list").json()["result"]["jobs"]
        status = printer.get("/printer/objects/query").json()["result"]["status"]

        assert (run["print_duration"], run["total_duration"]) == (540, 600)
        assert status["print_stats"]["print_duration"] == 540

    def test_has_no_controls_unless_asked(self) -> None:
        app, _ = create_app()

        assert TestClient(app).get("/emulator/seen").status_code == 404


class TestReports:
    def test_say_that_it_prints_before_the_history_does(self) -> None:
        app, _ = create_app(
            print_seconds=600, controls=True, announce_history_start=True
        )
        printer = TestClient(app)
        _upload(printer)
        with printer.websocket_connect("/websocket") as line:
            line.send_json(
                {
                    "id": 1,
                    "method": "printer.objects.subscribe",
                    "params": {"objects": {"print_stats": ["state"]}},
                }
            )
            line.receive_json()
            _start(printer)
            told = [line.receive_json() for _ in range(2)]

        assert [one["method"] for one in told] == [
            "notify_status_update",
            "notify_history_changed",
        ]
        assert told[0]["params"][0]["print_stats"]["state"] == "printing"


class TestKlipperRestart:
    def test_forgets_the_subscription_but_keeps_the_line_open(self) -> None:
        app, state = create_app(print_seconds=600)
        printer = TestClient(app)
        subscribe = {
            "method": "printer.objects.subscribe",
            "params": {"objects": {"print_stats": ["state"]}},
        }
        with printer.websocket_connect("/websocket") as line:
            line.send_json({"id": 1, **subscribe})
            line.receive_json()
            state.stop_klipper()
            while (left := line.receive_json())["method"] == "notify_status_update":
                pass
            line.send_json({"id": 2, **subscribe})
            refused = line.receive_json()
            state.start_klipper()
            ready = line.receive_json()
            line.send_json({"id": 3, **subscribe})
            accepted = line.receive_json()

        assert left["method"] == "notify_klippy_disconnected"
        assert refused["error"]["code"] == 503
        assert ready["method"] == "notify_klippy_ready"
        assert accepted["result"]["status"] == {"print_stats": {"state": "standby"}}

    def test_refuses_printer_requests_while_klipper_is_away(self) -> None:
        app, state = create_app()
        printer = TestClient(app)
        state.stop_klipper()

        assert printer.get("/printer/objects/query").status_code == 503
        assert printer.get("/server/info").json()["result"]["klippy_connected"] is False

    def test_ends_a_running_print_in_the_history(self) -> None:
        app, state = create_app(print_seconds=600, controls=True)
        printer = TestClient(app)
        _upload(printer)
        _start(printer)
        state.stop_klipper()
        [run] = printer.get("/server/history/list").json()["result"]["jobs"]

        assert run["status"] == "klippy_disconnect"


class TestHeaters:
    def test_keeps_a_sample_of_each_heater(self, printer: TestClient) -> None:
        _upload(printer)
        _start(printer)

        kept = printer.get("/server/temperature_store").json()["result"]

        assert kept == {
            "extruder": {"temperatures": [210.0], "targets": [210.0]},
            "heater_bed": {"temperatures": [60.0], "targets": [60.0]},
        }


class TestPage:
    def test_answers_for_the_console(self, printer: TestClient) -> None:
        assert printer.get("/server/gcode_store").json()["result"] == {
            "gcode_store": []
        }

    def test_names_the_objects_that_can_be_queried(self, printer: TestClient) -> None:
        names = printer.get("/printer/objects/list").json()["result"]["objects"]
        status = printer.get("/printer/objects/query").json()["result"]["status"]

        assert names == sorted(status)
        assert "extruder" in names


class TestObjects:
    def test_announces_the_objects_of_a_print(self, printer: TestClient) -> None:
        printer.post("/emulator/objects", json=["Clip 1", "Clip 2"])
        before = _objects(printer)
        _start(printer)
        printer.post('/printer/gcode/script?script=EXCLUDE_OBJECT NAME="clip 1"')

        assert before["objects"] == []
        assert [entry["name"] for entry in _objects(printer)["objects"]] == [
            "CLIP 1",
            "CLIP 2",
        ]
        assert _objects(printer)["excluded_objects"] == ["CLIP 1"]
        assert _objects(printer)["current_object"] == "CLIP 2"

    def test_forgets_what_was_skipped_when_the_next_print_starts(
        self, printer: TestClient
    ) -> None:
        printer.post("/emulator/objects", json=["A", "B"])
        _start(printer)
        printer.post("/printer/gcode/script?script=EXCLUDE_OBJECT NAME=A")
        printer.post("/emulator/finish")
        _start(printer)

        assert _objects(printer)["excluded_objects"] == []

    def test_can_answer_a_skip_that_it_does_not_carry_out(
        self, printer: TestClient
    ) -> None:
        printer.post("/emulator/objects?ignore_skips=true", json=["A", "B"])
        _start(printer)
        reply = printer.post("/printer/gcode/script?script=EXCLUDE_OBJECT NAME=A")

        assert reply.json() == {"result": "ok"}
        assert _objects(printer)["excluded_objects"] == []

    def test_has_no_objects_unless_asked(self, printer: TestClient) -> None:
        _start(printer)
        reply = printer.post("/printer/gcode/script?script=EXCLUDE_OBJECT NAME=A")

        assert reply.status_code == 400
        assert "exclude_object" not in _status(printer)
