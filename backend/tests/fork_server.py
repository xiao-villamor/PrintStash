"""Serve a module from forks of an interpreter that only ever imported it.

``python -m tests.fork_server <warm> <module> [argument...]`` imports the module
of ``warm`` (``package.module:attribute``) and calls the attribute, then runs
``python -m <module> [argument...]`` in a fork. The parent never serves, opens no
database and starts no thread, so each fork begins as a new process would, without
paying for the imports again.

* ``SIGHUP`` ends the server and every process it left behind.
* ``SIGUSR1`` starts a server when none runs.
* A server that exits cleanly or on ``SIGTERM`` is replaced, as the container's
  restart policy does. Any other exit ends this process with a failure.

The parent adopts orphans, so a worker that outlives its server stays in this
process tree even when it runs in its own session with its own environment.
"""

from __future__ import annotations

import ctypes
import importlib
import os
import runpy
import signal
import sys
from collections.abc import Iterator
from operator import attrgetter
from pathlib import Path

_PR_SET_CHILD_SUBREAPER = 36
_WATCHED = {signal.SIGHUP, signal.SIGUSR1, signal.SIGCHLD}
_REPLACED = {0, -signal.SIGTERM}


def _adopt_orphans() -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "cannot adopt orphaned processes")


def _warm(target: str) -> None:
    module, _, attribute = target.partition(":")
    attrgetter(attribute)(importlib.import_module(module))()


def _fork(module: str, arguments: list[str]) -> int:
    threads = len(list(Path("/proc/self/task").iterdir()))
    if threads != 1:
        raise RuntimeError(f"cannot fork a clean server from {threads} threads")
    sys.stdout.flush()
    sys.stderr.flush()
    server = os.fork()
    if server:
        return server
    signal.pthread_sigmask(signal.SIG_UNBLOCK, _WATCHED)
    sys.argv = [module, *arguments]
    runpy.run_module(module, run_name="__main__", alter_sys=True)
    sys.exit(0)


def _exits() -> Iterator[tuple[int, int]]:
    """Reap every child that has already exited."""
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return
        yield pid, os.waitstatus_to_exitcode(status)


def _end_descendants() -> None:
    """Kill children until none is left; the orphans of each become the next ones."""
    children = Path(f"/proc/self/task/{os.getpid()}/children")
    while running := children.read_text(encoding="ascii").split():
        for pid in running:
            os.kill(int(pid), signal.SIGKILL)
        os.waitpid(-1, 0)


def main(warm: str, module: str, *arguments: str) -> None:
    _adopt_orphans()
    signal.pthread_sigmask(signal.SIG_BLOCK, _WATCHED)
    _warm(warm)
    command = module, list(arguments)
    server: int | None = _fork(*command)
    while True:
        received = signal.sigwait(_WATCHED)
        if received == signal.SIGHUP:
            _end_descendants()
            server = None
        elif received == signal.SIGUSR1:
            server = server or _fork(*command)
        else:
            for pid, code in _exits():
                if pid != server:
                    continue
                if code not in _REPLACED:
                    _end_descendants()
                    sys.exit(f"{module} stopped with exit code {code}")
                server = _fork(*command)


if __name__ == "__main__":
    main(*sys.argv[1:])
