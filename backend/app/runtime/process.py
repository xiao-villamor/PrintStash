"""Run one external command without letting it outlive its supervisor."""

import os
import selectors
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from . import process_launcher as launcher

POLL_SECONDS = 0.25
CHUNK_BYTES = 1024 * 1024
DIAGNOSTIC_BYTES = 64 * 1024


class Cancelled(Exception):
    """The caller withdrew the operation while its command was running."""


class TimedOut(Exception):
    """The command exceeded its deadline."""


class NotStarted(Exception):
    """The host refused to start another process."""


@dataclass(frozen=True)
class Exit:
    status: int
    diagnostics: bytes = field(repr=False)


def supervise(
    executable: str,
    arguments: Sequence[str],
    *,
    environment: Mapping[str, str],
    directory: Path,
    timeout: float,
    cancelled: Callable[[], bool],
    consume: Callable[[bytes], None],
) -> Exit:
    """Stream stdout to ``consume`` and reap the whole process group on every exit."""
    deadline = time.monotonic() + timeout
    if cancelled():
        raise Cancelled
    try:
        process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-S",
                launcher.__file__,
                str(os.getpid()),
                executable,
                *arguments,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            start_new_session=True,
            env=dict(environment),
            cwd=directory,
        )
    except OSError as error:
        raise NotStarted from error
    diagnostics = bytearray()
    with process, selectors.DefaultSelector() as selector:
        try:
            assert process.stdout is not None and process.stderr is not None
            selector.register(process.stdout, selectors.EVENT_READ)
            selector.register(process.stderr, selectors.EVENT_READ)
            next_poll = time.monotonic() + POLL_SECONDS
            exited = False
            while selector.get_map() or not exited:
                for key, _events in selector.select(POLL_SECONDS):
                    chunk = os.read(key.fd, CHUNK_BYTES)
                    if not chunk:
                        selector.unregister(key.fileobj)
                    elif key.fileobj is process.stdout:
                        consume(chunk)
                    else:
                        diagnostics += chunk
                        del diagnostics[:-DIAGNOSTIC_BYTES]
                if not exited and _has_exited(process.pid):
                    exited = True
                    _kill_group(process.pid)
                if time.monotonic() >= deadline:
                    raise TimedOut
                if exited or time.monotonic() < next_poll:
                    continue
                if cancelled():
                    raise Cancelled
                next_poll = time.monotonic() + POLL_SECONDS
        finally:
            _kill_group(process.pid)
            status = process.wait()
    return Exit(status, bytes(diagnostics))


def _has_exited(pid: int) -> bool:
    """Observe the exit without reaping, so the group ID cannot be reused yet."""
    return os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is not None


def _kill_group(group: int) -> None:
    try:
        os.killpg(group, signal.SIGKILL)
    except ProcessLookupError:
        return
