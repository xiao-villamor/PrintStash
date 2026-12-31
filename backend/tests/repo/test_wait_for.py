"""A wait ends with what it waits for, a failure included.

Agents lost hours to loops that kept sleeping after the process they watched had died.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts/wait_for.py"


def _wait(*arguments: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, arguments)],
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.fixture
def ended() -> int:
    process = subprocess.Popen(["true"])
    process.wait()
    return process.pid


class TestWait:
    @pytest.mark.parametrize(
        ("text", "status"),
        [
            pytest.param("building\nDONE in 3 s\n", 0, id="done"),
            pytest.param("building\nError: no space\n", 1, id="failed"),
            pytest.param("Error: no space\nDONE\n", 1, id="failure-wins"),
        ],
    )
    def test_reads_the_outcome_from_the_log(self, tmp_path: Path, text, status):
        log = tmp_path / "build.log"
        log.write_text(text)

        result = _wait("--log", log, "--done", "DONE", "--failed", "Error")

        assert result.returncode == status
        assert text.strip() in result.stdout

    def test_a_process_that_ended_without_its_word_is_a_failure(self, tmp_path, ended):
        log = tmp_path / "server.log"
        log.write_text("starting\n")

        assert _wait("--log", log, "--done", "ready", "--pid", ended).returncode == 1

    def test_returns_when_the_process_ends(self):
        process = subprocess.Popen(["sleep", "0.5"])

        assert _wait("--pid", process.pid).returncode == 0
        assert process.wait(timeout=5) == 0

    def test_an_address_nobody_serves_fails_with_its_process(self, ended):
        assert _wait("--url", "http://127.0.0.1:9/", "--pid", ended).returncode == 1

    def test_gives_up_at_the_limit(self, tmp_path):
        result = _wait("--log", tmp_path / "none", "--done", "x", "--timeout", "0.3")

        assert result.returncode == 124

    @pytest.mark.parametrize(
        "arguments",
        [(), ("--done", "x"), ("--timeout", "1"), ("--url", "localhost/")],
        ids=["nothing", "no-log", "only-a-limit", "no-address"],
    )
    def test_refuses_a_wait_without_an_end(self, arguments):
        assert _wait(*arguments).returncode == 2
