"""Heavy commands of several checkouts take turns on one host.

A turn that outlived its command would stop every checkout, and a command that waited for
its own parent would never start.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts/heavy.py"


class Host:
    def __init__(self, root: Path) -> None:
        self.root = root

    def start(self, *command: str, **environment: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [sys.executable, str(SCRIPT), "--", *command],
            cwd=self.root,
            env={
                "PATH": os.environ["PATH"],
                "XDG_CACHE_HOME": str(self.root),
                "PRINTSTASH_HEAVY_SLOTS": "1",
                **environment,
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def hold(self) -> subprocess.Popen[str]:
        held = self.root / "held"
        process = self.start("sh", "-c", "touch held; exec sleep 60")
        deadline = time.monotonic() + 20
        while not held.exists():
            assert time.monotonic() < deadline
            time.sleep(0.02)
        return process


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path)


class TestTurns:
    def test_a_command_waits_until_the_turn_is_free(self, host):
        holder = host.hold()
        waiting = host.start("echo", "ran")
        assert waiting.stderr is not None
        told = [waiting.stderr.readline(), waiting.stderr.readline()]

        assert waiting.poll() is None
        holder.kill()
        output, _ = waiting.communicate(timeout=20)
        holder.communicate()

        assert output == "ran\n"
        assert "Waiting for a turn" in told[0]
        assert f"{holder.pid} {host.root}" in told[1]

    @pytest.mark.parametrize(
        "environment",
        [
            pytest.param({"PRINTSTASH_HEAVY_HELD": "1"}, id="inside-another"),
            pytest.param({"CI": "true"}, id="ci"),
            pytest.param({"PRINTSTASH_HEAVY_SLOTS": "0"}, id="turned-off"),
            pytest.param({"PRINTSTASH_HEAVY_SLOTS": "2"}, id="another-turn-free"),
        ],
    )
    def test_a_command_that_needs_no_turn_starts_at_once(self, host, environment):
        holder = host.hold()

        output, errors = host.start("echo", "ran", **environment).communicate(
            timeout=20
        )
        holder.kill()
        holder.communicate()

        assert (output, errors) == ("ran\n", "")

    def test_a_command_inside_the_turn_shares_it(self, host):
        nested = [sys.executable, str(SCRIPT), "--", "echo", "inside"]

        output, _ = host.start(*nested).communicate(timeout=20)

        assert output == "inside\n"


class TestCommand:
    def test_keeps_the_exit_status(self, host):
        process = host.start("sh", "-c", "exit 7")
        process.communicate(timeout=20)

        assert process.returncode == 7

    def test_names_a_command_that_does_not_exist(self, host):
        process = host.start("no-such-command")
        _, errors = process.communicate(timeout=20)

        assert process.returncode == 127
        assert "no-such-command" in errors
