"""Take a turn on a shared host before running a heavy command.

    python3 scripts/heavy.py -- pnpm typecheck

Several checkouts work on one machine. Two suites side by side finish sooner than four
that fight for the same cores. A command here waits for one of a few turns, half as many
as the host has cores, and then replaces this process. Its turn ends with it, even when
it is killed, because the kernel holds the lock.

A command inside another heavy command shares its turn, and CI takes none. Waiting never
blocks for good: after ten minutes the command runs anyway. `PRINTSTASH_HEAVY_SLOTS`
changes how many turns there are, and 0 turns them off.
"""

from __future__ import annotations

import fcntl
import os
import shlex
import sys
import time
from collections.abc import Mapping
from pathlib import Path

HELD = "PRINTSTASH_HEAVY_HELD"
LIMIT = "PRINTSTASH_HEAVY_SLOTS"
PATIENCE_SECONDS = 600
POLL_SECONDS = 0.25


def slots(environment: Mapping[str, str], cores: int) -> int:
    """How many heavy commands may run at once. Zero means no turn is needed."""
    if environment.get("CI") or environment.get(HELD):
        return 0
    if declared := environment.get(LIMIT):
        return max(0, int(declared))
    return max(1, cores // 2)


def directory(environment: Mapping[str, str]) -> Path:
    cache = environment.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(cache) / "printstash" / "heavy"


def _try(path: Path, command: str) -> int | None:
    """The descriptor that holds a turn, or None while another process does."""
    turn = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(turn, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(turn)
        return None
    os.ftruncate(turn, 0)
    os.pwrite(turn, f"{os.getpid()} {os.getcwd()}: {command}\n".encode(), 0)
    os.set_inheritable(turn, True)
    return turn


def take(count: int, root: Path, command: str, patience: float) -> int | None:
    """Wait for a turn. None when patience ran out."""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    paths = [root / f"{number}.lock" for number in range(count)]
    deadline = time.monotonic() + patience
    told = False
    while True:
        for path in paths:
            turn = _try(path, command)
            if turn is not None:
                return turn
        if not told:
            told = True
            print("Waiting for a turn. Running now:", file=sys.stderr)
            for path in paths:
                print(
                    f"  {path.read_text(errors='replace')[:160].strip()}",
                    file=sys.stderr,
                )
            sys.stderr.flush()
        if time.monotonic() >= deadline:
            print("No turn came free: running anyway.", file=sys.stderr, flush=True)
            return None
        time.sleep(POLL_SECONDS)


def main(arguments: list[str]) -> int:
    if len(arguments) < 2 or arguments[0] != "--":
        print(__doc__, file=sys.stderr)
        return 2
    command = arguments[1:]
    count = slots(os.environ, os.cpu_count() or 1)
    if count:
        take(count, directory(os.environ), shlex.join(command), PATIENCE_SECONDS)
        os.environ[HELD] = "1"
    try:
        os.execvp(command[0], command)
    except FileNotFoundError:
        print(f"{command[0]}: command not found", file=sys.stderr)
        return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
