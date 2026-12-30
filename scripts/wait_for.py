"""Wait for a process, a log line or an address, and return as soon as it is settled.

    python3 scripts/wait_for.py --pid 4242
    python3 scripts/wait_for.py --log build.log --done 'passed|DONE' --failed 'Error|FAILED'
    python3 scripts/wait_for.py --log server.log --done ready --pid 4242
    python3 scripts/wait_for.py --url http://127.0.0.1:8000/api/v1/health

It ends with 0 when the wait is over, 1 when `--failed` matched, or when the process
ended before its log said it was done, and 124 when `--timeout` passed. The last lines of the
log are printed in every case.

A command started in the background by an agent needs none of this: its host reports the end.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path
from urllib.request import urlopen

DONE, FAILED, TIMED_OUT = 0, 1, 124
POLL_SECONDS = 0.2


def running(pid: int) -> bool:
    """A process that ended but was not collected yet no longer runs."""
    try:
        state = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return state.rpartition(")")[2].split()[0] != "Z"


def answers(url: str) -> bool:
    try:
        with urlopen(url, timeout=2):
            return True
    except OSError:
        return False


def _text(log: Path | None) -> str:
    try:
        return log.read_text(encoding="utf-8", errors="replace") if log else ""
    except OSError:
        return ""


def settled(arguments: argparse.Namespace) -> int | None:
    """The exit status, or None while there is something to wait for."""
    alive = arguments.pid is None or running(arguments.pid)
    text = _text(arguments.log)
    if arguments.failed and re.search(arguments.failed, text):
        return FAILED
    if arguments.done:
        if re.search(arguments.done, text):
            return DONE
        return None if alive else FAILED
    if arguments.url:
        if answers(arguments.url):
            return DONE
        return None if alive else FAILED
    return None if alive and arguments.pid is not None else DONE


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--pid", type=int, help="the process to wait for")
    parser.add_argument("--log", type=Path, help="the file to read")
    parser.add_argument("--done", help="a pattern of the log that ends the wait")
    parser.add_argument("--failed", help="a pattern of the log that means failure")
    parser.add_argument("--url", help="an address that has to answer")
    parser.add_argument("--timeout", type=float, default=540, metavar="SECONDS")
    arguments = parser.parse_args()
    if (arguments.done or arguments.failed) and not arguments.log:
        parser.error("--done and --failed read --log")
    if arguments.pid is None and not arguments.done and not arguments.url:
        parser.error("name what ends the wait: --pid, --done or --url")
    if arguments.url and not arguments.url.startswith(("http://", "https://")):
        parser.error("--url needs a complete address, such as http://127.0.0.1:8000/")
    if arguments.done and arguments.url:
        parser.error("--done and --url are two different waits")
    deadline = time.monotonic() + arguments.timeout
    while (status := settled(arguments)) is None:
        if time.monotonic() >= deadline:
            print(
                f"Still waiting after {arguments.timeout:g} seconds.", file=sys.stderr
            )
            status = TIMED_OUT
            break
        time.sleep(POLL_SECONDS)
    print("\n".join(_text(arguments.log).splitlines()[-20:]))
    return status


if __name__ == "__main__":
    sys.exit(main())
