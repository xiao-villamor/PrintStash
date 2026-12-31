"""No external command outlives the operation, or the process, that started it.

A surviving writer would keep changing a repository after PrintStash released
its backup fence and recorded the operation as cancelled.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.modules.backups.rustic import process

DESCENDANT = (
    "import subprocess,sys;"
    "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(600)']);"
    "print(p.pid,flush=True);"
)


def _supervise(code: str, directory: Path, **overrides) -> process.Exit:
    options = {
        "environment": {},
        "directory": directory,
        "timeout": 30,
        "cancelled": lambda: False,
        "consume": lambda _chunk: None,
        **overrides,
    }
    return process.supervise(sys.executable, ["-c", code], **options)


def _await_exit(pid: int) -> None:
    deadline = time.monotonic() + 10
    state = "unknown"
    while time.monotonic() < deadline:
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except FileNotFoundError, ProcessLookupError:
            return
        if state == "Z":
            return
    pytest.fail(f"process {pid} is still in state {state}")


class TestSupervise:
    def test_returns_the_exit_status(self, tmp_path: Path) -> None:
        result = _supervise("raise SystemExit(3)", tmp_path)

        assert result.status == 3

    def test_drains_both_streams(self, tmp_path: Path) -> None:
        received = bytearray()

        result = _supervise(
            "import os\n"
            "for _ in range(64):\n"
            " os.write(1,b'o'*65536); os.write(2,b'e'*65536)\n"
            "os.write(2,b'last')",
            tmp_path,
            consume=received.extend,
        )

        assert len(received) == 4 * 1024 * 1024
        assert result.diagnostics == b"e" * (process.DIAGNOSTIC_BYTES - 4) + b"last"

    def test_finishes_when_a_descendant_keeps_the_output_open(
        self, tmp_path: Path
    ) -> None:
        received = bytearray()

        result = _supervise(DESCENDANT, tmp_path, consume=received.extend)

        assert result.status == 0
        _await_exit(int(received))

    def test_never_starts_a_cancelled_command(self, tmp_path: Path) -> None:
        with pytest.raises(process.Cancelled):
            _supervise(
                "open('started','w')",
                tmp_path,
                cancelled=lambda: True,
            )

        assert not (tmp_path / "started").exists()

    def test_kills_descendants_on_cancellation(self, tmp_path: Path) -> None:
        received = bytearray()

        with pytest.raises(process.Cancelled):
            _supervise(
                f"import os,time;print(os.getpid());{DESCENDANT}time.sleep(600)",
                tmp_path,
                consume=received.extend,
                cancelled=lambda: received.count(b"\n") == 2,
            )

        leader, descendant = map(int, received.split())
        _await_exit(leader)
        _await_exit(descendant)

    def test_kills_a_command_past_its_deadline(self, tmp_path: Path) -> None:
        received = bytearray()

        with pytest.raises(process.TimedOut):
            _supervise(
                "import os,time;print(os.getpid(),flush=True);time.sleep(600)",
                tmp_path,
                timeout=1.5,
                consume=received.extend,
            )

        _await_exit(int(received))

    def test_kills_the_command_when_its_consumer_fails(self, tmp_path: Path) -> None:
        received = bytearray()

        def refuse(chunk: bytes) -> None:
            received.extend(chunk)
            raise LookupError("full")

        with pytest.raises(LookupError, match="full"):
            _supervise(
                "import os,time;print(os.getpid(),flush=True);time.sleep(600)",
                tmp_path,
                consume=refuse,
            )

        _await_exit(int(received))

    def test_reports_an_executable_the_host_cannot_run(self, tmp_path: Path) -> None:
        result = process.supervise(
            str(tmp_path / "absent"),
            [],
            environment={},
            directory=tmp_path,
            timeout=30,
            cancelled=lambda: False,
            consume=lambda _chunk: None,
        )

        assert result.status == process.launcher.LAUNCH_FAILED

    def test_dies_with_its_supervisor(self, tmp_path: Path) -> None:
        supervisor = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys;from pathlib import Path;"
                "from app.modules.backups.rustic import process;"
                "process.supervise(sys.executable,"
                "['-c','import os,time;print(os.getpid(),flush=True);time.sleep(600)'],"
                "environment={},directory=Path.cwd(),timeout=600,"
                "cancelled=lambda:False,"
                "consume=lambda chunk:(sys.stdout.buffer.write(chunk),"
                "sys.stdout.flush()))",
            ],
            stdout=subprocess.PIPE,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
            cwd=tmp_path,
        )
        with supervisor:
            assert supervisor.stdout is not None
            child = int(supervisor.stdout.readline())
            supervisor.send_signal(signal.SIGKILL)

        _await_exit(child)
