"""A test whose product stops answering fails by name; it never hangs the run.

Breaking WebSocket revocation used to leave the suite waiting for a close that
never came, until CI ended the whole job without saying which test it was. Each
case here starts a wait that nothing will end.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
import tomllib
from pathlib import Path

import pytest
import pytest_asyncio
import yaml
from starlette.applications import Starlette
from starlette.routing import WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocket, WebSocketDisconnect

from tests import _bounds
from tests.paths import BACKEND_DIR, REPO_ROOT

HANGS = """
import asyncio
import threading

import pytest


def _for_ever():
    threading.Event().wait()


@pytest.fixture
def stuck_setup():
    _for_ever()


@pytest.fixture
def stuck_teardown():
    yield
    _for_ever()


@pytest.mark.parametrize("case", ["first", "second"])
def test_hangs_in_its_body(case):
    if case == "second":
        _for_ever()


@pytest.mark.asyncio
async def test_hangs_while_awaiting():
    await asyncio.Event().wait()


def test_hangs_in_setup(stuck_setup):
    pass


def test_hangs_in_teardown(stuck_teardown):
    pass


def test_hangs_in_teardown_after_failing(stuck_teardown):
    raise AssertionError("the real reason")


def test_after_the_hang():
    pass
"""


def _run(tmp_path: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run ``HANGS`` with the suite's own configuration and a two-second limit."""
    module = tmp_path / "test_hangs.py"
    module.write_text(HANGS)
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("PYTEST_", "COV_"))
    }
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(BACKEND_DIR / "pyproject.toml"),
            "-p",
            "tests._bounds",
            "-p",
            "no:randomly",
            "-p",
            "no:cacheprovider",
            "-o",
            "faulthandler_timeout=2",
            "-q",
            str(module),
            *arguments,
        ],
        cwd=BACKEND_DIR,
        env={**environment, "PYTHONPATH": str(BACKEND_DIR)},
        capture_output=True,
        text=True,
        timeout=60,
    )


def _socket_app(serve) -> TestClient:
    async def endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        try:
            await serve(websocket)
        except WebSocketDisconnect:
            pass

    return TestClient(Starlette(routes=[WebSocketRoute("/live", endpoint)]))


async def _stay_silent(websocket: WebSocket) -> None:
    await websocket.receive_text()


async def _keep_talking(websocket: WebSocket) -> None:
    while True:
        await websocket.send_json("frame")
        await asyncio.sleep(0.01)


async def _say_goodbye(websocket: WebSocket) -> None:
    await websocket.send_json("frame")
    await websocket.close(code=1008)


class TestFixtureIsolation:
    @pytest_asyncio.fixture
    async def fixture_loop(self):
        loop = asyncio.get_running_loop()
        yield loop
        assert asyncio.get_running_loop() is loop

    @pytest.mark.asyncio
    async def test_async_fixture_uses_the_test_loop(
        self, fixture_loop, pytestconfig
    ) -> None:
        assert pytestconfig.getini("asyncio_default_fixture_loop_scope") == "function"
        assert asyncio.get_running_loop() is fixture_loop


class TestLimitForEveryTest:
    @pytest.mark.parametrize(
        ("test", "stuck_in"),
        [
            pytest.param("body", "test_hangs_in_its_body", id="body"),
            pytest.param("setup", "stuck_setup", id="setup"),
            pytest.param("teardown", "stuck_teardown", id="teardown"),
            pytest.param(
                "after_failing", "stuck_teardown", id="teardown-after-failure"
            ),
        ],
    )
    def test_prints_where_a_hanging_test_is_stuck(
        self, tmp_path: Path, test: str, stuck_in: str
    ) -> None:
        ended = _run(tmp_path, "-n", "0", "-k", test)

        assert ended.returncode == 1, ended.stdout + ended.stderr
        assert "Timeout (0:00:02)!" in ended.stderr
        assert f"in {stuck_in}" in ended.stderr

    def test_names_a_suspended_test_in_a_serial_lane(self, tmp_path: Path) -> None:
        ended = _run(tmp_path, "-n", "0", "-vv", "-k", "awaiting")

        assert ended.returncode == 1, ended.stdout + ended.stderr
        assert "Timeout (0:00:02)!" in ended.stderr
        assert "::test_hangs_while_awaiting" in ended.stdout

    def test_names_the_hanging_test_under_xdist(self, tmp_path: Path) -> None:
        ended = _run(tmp_path, "-n", "1", "-k", "body or after_the_hang")

        assert ended.returncode == 1, ended.stdout + ended.stderr
        assert "::test_hangs_in_its_body[second]" in ended.stdout
        assert "1 failed, 2 passed" in ended.stdout

    def test_leaves_a_declared_wait_time_outside_builds_to_report_itself(self) -> None:
        project = tomllib.loads((BACKEND_DIR / "pyproject.toml").read_text())
        limit = project["tool"]["pytest"]["ini_options"]["faulthandler_timeout"]
        workflow = yaml.safe_load(
            (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text()
        )

        assert limit > 300
        assert limit * 2 < workflow["jobs"]["backend"]["timeout-minutes"] * 60

    def test_the_suite_installs_the_teardown_limit(self, request) -> None:
        installed = request.config.hook.pytest_runtest_teardown.get_hookimpls()

        assert _bounds.pytest_runtest_teardown in [
            implementation.function for implementation in installed
        ]


class TestBoundedWebsocketReceive:
    def test_names_a_socket_that_stays_open_in_silence(self, monkeypatch) -> None:
        monkeypatch.setattr(_bounds, "SOCKET_SECONDS", 0.1)

        with _socket_app(_stay_silent).websocket_connect("/live") as socket:
            with pytest.raises(pytest.fail.Exception, match="/live still open"):
                with pytest.raises(WebSocketDisconnect):
                    socket.receive_json()

    def test_still_delivers_what_the_server_sends(self) -> None:
        with _socket_app(_say_goodbye).websocket_connect("/live") as socket:
            assert socket.receive_json() == "frame"


class TestReceivedUntilClosed:
    def test_returns_the_messages_with_the_close_code(self) -> None:
        with _socket_app(_say_goodbye).websocket_connect("/live") as socket:
            assert _bounds.received_until_closed(socket) == (["frame"], 1008)

    def test_names_a_socket_that_never_stops_sending(self, monkeypatch) -> None:
        monkeypatch.setattr(_bounds, "SOCKET_SECONDS", 0.2)

        with _socket_app(_keep_talking).websocket_connect("/live") as socket:
            with pytest.raises(pytest.fail.Exception, match="server to close it"):
                _bounds.received_until_closed(socket)


class TestWithin:
    def test_returns_what_the_call_returns(self) -> None:
        assert _bounds.within(5, "a value", lambda: 7) == 7

    def test_passes_on_a_timeout_the_call_raised(self) -> None:
        def expired() -> None:
            raise TimeoutError("its own deadline")

        with pytest.raises(TimeoutError, match="its own deadline"):
            _bounds.within(5, "a value", expired)

    def test_names_what_never_arrived(self) -> None:
        release = threading.Event()
        try:
            with pytest.raises(pytest.fail.Exception, match="waiting for the reply"):
                _bounds.within(0.05, "the reply", release.wait)
        finally:
            release.set()


class TestHappens:
    def test_names_an_event_nobody_set(self, monkeypatch) -> None:
        monkeypatch.setattr(_bounds, "EVENT_SECONDS", 0.05)

        with pytest.raises(pytest.fail.Exception, match="waiting for the capture"):
            asyncio.run(_bounds.happens(asyncio.Event(), "the capture"))
