"""The template process itself: what it refuses, and how it ends.

It is the one process every mesh worker is forked from, so anything it holds
is inherited by all of them. It will not serve with a second thread alive, it
only starts jobs for well-formed requests and it does not outlive its owner.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys

import pytest

from app.modules.media import worker_template
from tests._bounds import within
from tests.paths import BACKEND_DIR


def _template(code: str | None = None):
    owner, inherited = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    argv = (
        [sys.executable, "-m", "app.modules.media.worker_template"]
        if code is None
        else [sys.executable, "-c", code]
    )
    process = subprocess.Popen(
        [*argv, str(inherited.fileno())],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        pass_fds=(inherited.fileno(),),
        env={**os.environ, "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1"},
        cwd=BACKEND_DIR,
    )
    inherited.close()
    return process, owner


def _job(owner: socket.socket) -> tuple[socket.socket, int]:
    """Request one job; return its connection and the pipe end that releases it."""
    job, handed = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    read_end, write_end = os.pipe()
    request = b'{"arguments": [], "environment": {}, "descriptors": []}'
    job.settimeout(30)
    job.sendall(worker_template.LENGTH.pack(len(request)) + request)
    socket.send_fds(owner, [worker_template.JOB], [handed.fileno(), read_end])
    handed.close()
    os.close(read_end)
    return job, write_end


def _announcement(process: subprocess.Popen) -> bytes:
    assert process.stdout is not None
    return within(60, "the template to announce itself", process.stdout.readline)


def _read_once_released(read_end: int) -> bytes:
    """What the pipe held once every copy of its write end was closed."""
    return within(
        30, "the template to close its descriptor", lambda: os.read(read_end, 16)
    )


class TestServe:
    def test_announces_its_virtual_size_when_ready(self) -> None:
        process, owner = _template()

        line = _announcement(process)

        owner.close()
        process.wait(timeout=30)
        process.stdout.close()
        assert (line.startswith(worker_template.READY), int(line.split()[1]) > 0) == (
            True,
            True,
        )

    def test_serves_with_its_preloaded_heap_frozen(self) -> None:
        # A worker inherits whatever the template froze; report the frozen
        # object count in place of the virtual size the template announces.
        process, owner = _template(
            "import gc, sys\n"
            "from app.modules.media import worker_template\n"
            "worker_template._virtual_size = gc.get_freeze_count\n"
            "sys.exit(worker_template.main(sys.argv[1:]))\n"
        )

        line = _announcement(process)

        owner.close()
        process.wait(timeout=30)
        process.stdout.close()
        assert int(line.split()[1]) > 0

    def test_exits_when_its_owner_goes_away(self) -> None:
        process, owner = _template()
        _announcement(process)

        owner.close()

        assert process.wait(timeout=30) == 0
        process.stdout.close()

    def test_refuses_to_serve_with_a_second_thread_alive(self) -> None:
        process, owner = _template(
            "import sys\n"
            "import app.modules.media.worker_template as template\n"
            "template.PRELOAD = ('tests.fakes.thread_at_import',)\n"
            "raise SystemExit(template.serve(int(sys.argv[1])))\n"
        )

        code = process.wait(timeout=60)

        owner.close()
        announced = process.stdout.read()
        process.stdout.close()
        assert (code, announced) == (worker_template.REFUSED_THREADS, b"")

    def test_ignores_a_message_that_is_not_a_job(self) -> None:
        process, owner = _template()
        _announcement(process)

        owner.send(b"hey")
        owner.close()

        assert process.wait(timeout=30) == 0
        process.stdout.close()

    def test_keeps_nothing_handed_over_with_a_message_that_is_not_a_job(self) -> None:
        process, owner = _template()
        _announcement(process)
        read_end, write_end = os.pipe()

        socket.send_fds(owner, [b"hey"], [write_end])
        os.close(write_end)

        released = _read_once_released(read_end)
        still_serving = process.poll() is None
        os.close(read_end)
        owner.close()
        process.wait(timeout=30)
        process.stdout.close()
        assert (released, still_serving) == (b"", True)

    def test_keeps_serving_when_a_finished_job_has_no_listener(self) -> None:
        process, owner = _template(
            "import os, sys\n"
            "from app.modules.media import worker_template as template\n"
            "def work(request, handed):\n"
            "    os.read(handed[0], 1)\n"
            "    os._exit(0)\n"
            "template._become_worker = work\n"
            "raise SystemExit(template.serve(int(sys.argv[1])))\n"
        )
        _announcement(process)
        abandoned, release = _job(owner)
        abandoned.recv(worker_template.PID.size)

        abandoned.close()
        os.close(release)

        job, release = _job(owner)
        started = job.recv(worker_template.PID.size)
        os.close(release)
        status = job.recv(worker_template.STATUS.size)
        job.close()
        owner.close()
        process.wait(timeout=30)
        process.stdout.close()
        assert (len(started), status) == (
            worker_template.PID.size,
            worker_template.STATUS.pack(0),
        )

    def test_forks_nothing_for_a_malformed_request(self) -> None:
        process, owner = _template()
        _announcement(process)
        job, handed = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        read_end, write_end = os.pipe()
        socket.send_fds(owner, [worker_template.JOB], [handed.fileno(), write_end])
        handed.close()
        os.close(write_end)
        job.settimeout(30)

        job.sendall(worker_template.LENGTH.pack(2) + b"[]")

        refused = job.recv(worker_template.PID.size)
        output = _read_once_released(read_end)
        job.close()
        os.close(read_end)
        owner.close()
        process.wait(timeout=30)
        process.stdout.close()
        assert (refused, output) == (b"", b"")


class TestForkFailureExit:
    @pytest.mark.parametrize(
        "fault,expected",
        [
            ("none", 0),
            ("code", 7),
            ("text", 1),
            ("memory", None),
            ("early_memory", None),
            ("descriptors", 1),
        ],
    )
    def test_preserves_supervised_worker_exit(self, fault, expected):
        from app.modules.media.worker_bootstrap import RESOURCE_EXIT

        code = """
import os, sys
from app.modules.media import worker_template, worker_bootstrap
fault = sys.argv[1]
def execute(arguments):
    assert arguments[1] == str(os.getppid())
    if fault == 'memory': raise MemoryError()
    raise SystemExit(None if fault == 'none' else 7 if fault == 'code' else 'private failure')
worker_bootstrap.main = execute
if fault == 'early_memory':
    def unavailable(path): raise MemoryError()
    os.listdir = unavailable
request = {'descriptors': [], 'environment': dict(os.environ), 'arguments': ['4096', '0', 'fake']}
worker_template._become_worker(request, [1, 2] if fault == 'descriptors' else [1])
"""
        result = subprocess.run(
            [sys.executable, "-c", code, fault],
            cwd=BACKEND_DIR,
            capture_output=True,
            timeout=30,
        )
        assert result.returncode == (
            RESOURCE_EXIT if fault in {"memory", "early_memory"} else expected
        )
        assert result.stdout == b""


def _verify_in_fresh_template(code: str, seconds: float) -> int | None:
    # pytest itself may run background threads. Match the launcher's
    # single-threaded interpreter and prove the verifier was reaped.
    script = f"""
import os, time
from app.modules.media import worker_template as template
def probe():
    {code}
result = template._isolated_probe(probe, {seconds!r})
try:
    os.waitpid(-1, os.WNOHANG)
except ChildProcessError:
    print(result)
else:
    raise AssertionError("unreaped verifier")
"""
    out = subprocess.check_output(
        [sys.executable, "-c", script],
        cwd=BACKEND_DIR,
        text=True,
        timeout=15,
    ).strip()
    return None if out == "None" else int(out)


class TestIsolatedProbe:
    @pytest.mark.parametrize("mask", [0, 13, 31])
    def test_transports_a_completed_probe_out_of_the_template(self, mask):
        assert _verify_in_fresh_template(f"return {mask}", 5) == mask

    @pytest.mark.parametrize(
        "code",
        [
            "raise RuntimeError('unavailable')",
            "os._exit(0)",
            "os._exit(65)",
            "time.sleep(10); return 1",
        ],
    )
    def test_reaps_an_incomplete_template_probe(self, code):
        assert _verify_in_fresh_template(code, 0.3) is None
