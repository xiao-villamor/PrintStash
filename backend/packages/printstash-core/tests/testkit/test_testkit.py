"""The shared test kit: printer emulators, a print simulator, and a recorder.

`printstash_core_testkit` is shipped as its own package so the backend's contract
tier and this package's tests use the *same* fakes. That is the point: a
contract test is only worth running if the fake it runs against enforces the same
protocol the real printer does, and two separately-maintained copies of a fake
diverge quietly. So the kit is production code for testing purposes, and it gets
tested like production code.

Three pieces, three reasons:

**`PrintSim` takes an injected clock.** A print simulator that read the wall clock
would make every test that advances a print either slow or flaky. The clock is a
parameter, so a test moves time by assignment — and the state machine's
transitions (a pause freezing progress, a resume continuing from where it
stopped) are exact rather than approximate.

**`Recorder` hands out copies.** A test asserts on what a fake received; if the
recorder returned its own list, a test that filtered or cleared the result would
corrupt the next assertion in the same test.

**`start_server` binds a real loopback socket.** Contract tests exist to exercise
real HTTP — connection handling, headers, status codes — so an in-process
transport would defeat their whole purpose.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from printstash_core_testkit import (
    COMPLETE,
    PAUSED,
    PRINTING,
    PrintSim,
    Received,
    Recorder,
    start_server,
)
from printstash_core_testkit.mock_octoprint import create_app as create_octoprint_app
from printstash_core_testkit.mock_printer import MockState, create_app
from printstash_core_testkit.mock_prusalink import create_app as create_prusalink_app


def _sim(now: list[float]) -> PrintSim:
    return PrintSim(
        total_mm=100.0,
        total_seconds=20.0,
        print_seconds=10.0,
        monotonic=lambda: now[0],
    )


class TestPrintSim:
    def test_reports_progress_from_the_injected_clock(self) -> None:
        now = [10.0]
        sim = _sim(now)
        sim.start("part.gcode")

        now[0] = 12.5

        # 2.5s of a 10s print. Reading the wall clock instead would make every
        # test that advances a print slow or flaky.
        assert sim.state == PRINTING
        assert sim.progress() == 0.25

    def test_freezes_progress_while_paused(self) -> None:
        now = [10.0]
        sim = _sim(now)
        sim.start("part.gcode")
        now[0] = 12.5
        sim.pause()

        now[0] = 20.0

        # A pause that kept accruing progress would let a test's paused printer
        # silently finish.
        assert sim.state == PAUSED
        assert sim.progress() == 0.25

    def test_continues_from_where_it_paused(self) -> None:
        now = [10.0]
        sim = _sim(now)
        sim.start("part.gcode")
        now[0] = 12.5
        sim.pause()
        now[0] = 20.0
        sim.resume()

        now[0] = 27.5

        assert sim.progress() == 1.0

    def test_emergency_stop_drops_the_active_filename(self) -> None:
        now = [10.0]
        sim = _sim(now)
        sim.start("part.gcode")
        now[0] = 12.5
        sim.pause()

        sim.emergency_stop()

        assert sim.state == "standby"
        assert sim.filename == ""
        assert sim.progress() == 0.25

    def test_reports_full_progress_once_the_print_time_has_elapsed(self) -> None:
        now = [10.0]
        sim = _sim(now)
        sim.start("part.gcode")

        now[0] = 20.0

        assert sim.progress() == 1.0

    def test_turns_over_to_complete_when_progress_is_read(self) -> None:
        now = [10.0]
        sim = _sim(now)
        sim.start("part.gcode")
        now[0] = 20.0

        sim.progress()

        # The transition is lazy: it happens inside `progress()`, not on a
        # timer. A test that advances the clock and then reads `state` alone
        # still sees `printing` — which is worth knowing, because it looks like
        # a bug in the simulator rather than in the test.
        assert sim.state == COMPLETE

    def test_does_not_turn_over_until_progress_is_read(self) -> None:
        now = [10.0]
        sim = _sim(now)
        sim.start("part.gcode")

        now[0] = 20.0

        assert sim.state == PRINTING


class TestMoonrakerFiles:
    def test_download_returns_uploaded_bytes(self) -> None:
        app, _ = create_app()
        content = b"; revision B\r\nG28\n"
        with TestClient(app) as client:
            client.post(
                "/server/files/upload", files={"file": ("part.gcode", content)}
            ).raise_for_status()

            response = client.get("/server/files/gcodes/part.gcode")

            assert response.status_code == 200
            assert response.content == content

    def test_deleted_upload_is_unavailable(self) -> None:
        app, _ = create_app()
        path = "/server/files/gcodes/part.gcode"
        with TestClient(app) as client:
            client.post(
                "/server/files/upload", files={"file": ("part.gcode", b"G28")}
            ).raise_for_status()
            client.delete(path).raise_for_status()

            assert client.get(path).status_code == 404


class TestMoonrakerHistory:
    def test_reports_when_a_completed_run_started(self) -> None:
        now = [10.0]
        state = MockState(total_mm=100.0, total_seconds=20.0, print_seconds=10.0)
        state.sim = _sim(now)
        state.start("part.gcode")

        now[0] = 30.0
        state.status()

        [run] = state.history
        assert run["filename"] == "part.gcode"
        assert run["status"] == "completed"
        assert run["start_time"] <= run["end_time"]


class TestOctoPrintStart:
    """OctoPrint selects no file while it has a print, whatever its state."""

    @pytest.mark.parametrize("state", ["printing", "paused", "cancelling"])
    def test_refuses_a_start_over_a_print(self, state: str) -> None:
        app, sim = create_octoprint_app(print_seconds=600)
        sim.start("on-the-bed.gcode")
        if state != "printing":
            sim.pause()
        if state == "cancelling":
            sim.cancel()

        reply = TestClient(app).post(
            "/api/files/local/existing.gcode", json={"command": "select", "print": True}
        )

        assert reply.status_code == 409
        assert sim.filename == "on-the-bed.gcode"

    def test_a_cancel_counts_as_printing_until_it_ends(self) -> None:
        app, sim = create_octoprint_app(print_seconds=600, cancel_seconds=0.0)
        client = TestClient(app)
        sim.start("on-the-bed.gcode")
        sim.cancel()

        def flags() -> tuple[bool, bool, bool]:
            shown = client.get("/api/printer").json()["state"]["flags"]
            return shown["printing"], shown["cancelling"], shown["ready"]

        assert flags() == (True, True, False)
        assert flags() == (False, False, True)

    def test_a_finished_print_counts_as_printing_until_its_last_moves(self) -> None:
        app, sim = create_octoprint_app(print_seconds=600, finishing_seconds=600)
        client = TestClient(app)
        sim.start("on-the-bed.gcode")
        sim.seek(1.0)

        shown = client.get("/api/printer").json()["state"]
        reply = client.post(
            "/api/files/local/existing.gcode", json={"command": "select", "print": True}
        )

        assert (shown["text"], shown["flags"]["printing"]) == ("Finishing", True)
        assert reply.status_code == 409

    def test_an_announced_end_comes_before_the_printer_rests(self) -> None:
        app, sim = create_octoprint_app(print_seconds=600, finishing_seconds=600)
        client = TestClient(app)
        sim.start("on-the-bed.gcode")
        session = client.post("/api/login").json()["session"]
        with client.websocket_connect("/sockjs/websocket") as socket:
            socket.receive_json()
            socket.send_json({"auth": f"printstash:{session}"})
            socket.receive_json()
            sim.seek(1.0)

            messages = [socket.receive_json() for _ in range(2)]

        assert messages[0]["event"]["type"] == "PrintDone"
        assert messages[1]["current"]["state"]["flags"]["printing"] is True


class TestPrusaLinkJob:
    """Both programs forget a job when it ends, and keep showing how it ended."""

    @pytest.mark.parametrize("storage", ["/usb", "/local"])
    def test_a_finished_print_leaves_no_job(self, storage: str) -> None:
        app, sim = create_prusalink_app(storage_path=storage, print_seconds=600)
        client = TestClient(app)
        sim.start("existing.gcode")
        running = client.get("/api/v1/status").json()
        sim.seek(1.0)

        ended = client.get("/api/v1/status").json()

        assert (running["printer"]["state"], running["job"]["id"]) == ("PRINTING", 1)
        assert ended["printer"]["state"] == "FINISHED"
        assert "job" not in ended
        assert client.get("/api/v1/job").status_code == 204

    def test_buddy_attention_is_a_paused_job_that_does_not_resume(self) -> None:
        app, sim = create_prusalink_app(storage_path="/usb", print_seconds=600)
        client = TestClient(app)
        sim.start("existing.gcode")
        sim.pause()
        app.state.needs_attention = True

        state = client.get("/api/v1/status").json()["printer"]["state"]

        assert (state, client.get("/api/v1/job").json()["state"]) == (
            "ATTENTION",
            "PAUSED",
        )
        assert client.put("/api/v1/job/1/resume").status_code == 409

    def test_a_command_for_another_job_is_not_found(self) -> None:
        app, sim = create_prusalink_app(storage_path="/usb", print_seconds=600)
        sim.start("existing.gcode")

        assert TestClient(app).delete("/api/v1/job/9").status_code == 404
        assert sim.state == "printing"

    @pytest.mark.parametrize(
        ("overwrite", "status"), [("?0", 409), ("?1", 201)], ids=["keep", "replace"]
    )
    def test_replaces_a_file_only_when_asked(self, overwrite: str, status: int) -> None:
        app, _sim = create_prusalink_app(storage_path="/usb")

        reply = TestClient(app).put(
            "/api/v1/files/usb/existing.gcode",
            content=b"G28",
            headers={"Overwrite": overwrite},
        )

        assert reply.status_code == status


class TestRecorder:
    def test_records_what_a_fake_received(self) -> None:
        recorder = Recorder()
        received = Received("webhook", "POST", "/event", {})

        recorder.record(received)

        assert recorder.for_target("webhook") == [received]

    def test_hands_out_a_copy_of_its_history(self) -> None:
        recorder = Recorder()
        received = Received("webhook", "POST", "/event", {})
        recorder.record(received)

        recorder.all().clear()

        # A test that filters or clears the returned list must not corrupt the
        # next assertion in the same test.
        assert recorder.for_target("webhook") == [received]

    def test_reports_nothing_for_a_target_that_received_nothing(self) -> None:
        assert Recorder().for_target("webhook") == []

    def test_counts_repeat_calls_by_name(self) -> None:
        recorder = Recorder()

        # Used by the flaky-endpoint fakes to fail the first N attempts and then
        # succeed, which is how retry behaviour is tested without patching.
        assert recorder.bump("retry") == 1
        assert recorder.bump("retry") == 2


class TestStartServer:
    def test_serves_the_app_on_a_real_loopback_socket(self) -> None:
        app, _ = create_octoprint_app()
        server = start_server(app)

        try:
            # A real socket, not an in-process transport: contract tests exist
            # to exercise actual HTTP, and the port is chosen by the OS so
            # parallel workers cannot collide.
            assert server.base_url == f"http://127.0.0.1:{server.port}"
            assert server.port > 0
        finally:
            server.stop()
