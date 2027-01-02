"""Bind one external command to the life of the process that started it."""

import ctypes
import os
import resource
import signal
import sys

PR_SET_PDEATHSIG = 1
LAUNCH_FAILED = 127


def main(parent: str, executable: str, *arguments: str) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0:
        os._exit(LAUNCH_FAILED)
    if os.getppid() != int(parent):
        os._exit(LAUNCH_FAILED)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        os.execve(executable, [executable, *arguments], os.environ)
    except OSError:
        os._exit(LAUNCH_FAILED)


if __name__ == "__main__":
    main(*sys.argv[1:])
