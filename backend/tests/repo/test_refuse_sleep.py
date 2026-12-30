"""An agent hook refuses commands that only wait, and nothing else.

A false refusal stops useful work, so commands that merely mention `sleep` have to pass.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from tests.paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts/agent_hooks/refuse_sleep.py"


def _refused(command: str, **given: object) -> bool:
    event = {"tool_name": "Bash", "tool_input": {"command": command, **given}}
    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=json.dumps(event),
        capture_output=True,
        text=True,
        check=True,
    )
    if not result.stdout:
        return False
    answer = json.loads(result.stdout)["hookSpecificOutput"]
    assert answer["hookEventName"] == "PreToolUse"
    assert "wait_for.py" in answer["permissionDecisionReason"]
    return answer["permissionDecision"] == "deny"


class TestRefuseSleep:
    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("sleep 570; tail log", id="long-pause"),
            pytest.param("sleep 2m", id="minutes"),
            pytest.param("until grep -q DONE log; do sleep 5; done", id="until"),
            pytest.param("while pgrep x; do sleep 1; done", id="while"),
            pytest.param(
                "for i in $(seq 56); do grep -q D o && break; sleep 10; done", id="seq"
            ),
            pytest.param("for i in {1..30}; do sleep 2; done", id="range"),
            pytest.param("for i in 1 2 3; do\n  sleep 50\ndone", id="listed"),
        ],
    )
    def test_refuses_a_command_that_waits(self, command):
        assert _refused(command)

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("sleep 2; curl localhost", id="short-pause"),
            pytest.param("for i in 1 2 3; do sleep 1; done", id="short-loop"),
            pytest.param("grep -rn 'sleep 600' scripts", id="quoted"),
            pytest.param("cat > a.sh <<'E'\nsleep 600\nE\nbash -n a.sh", id="heredoc"),
            pytest.param("for f in *.py; do ruff check $f; done", id="loop"),
            pytest.param("python3 scripts/wait_for.py --pid 1", id="wait-for"),
        ],
    )
    def test_lets_work_pass(self, command):
        assert not _refused(command)

    def test_lets_a_background_command_wait(self):
        assert not _refused("sleep 600", run_in_background=True)
