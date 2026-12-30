"""Run first the tests a change edits, so its author hears about them early.

    python3 scripts/ci_first_tests.py python --base HEAD^1
    python3 scripts/ci_first_tests.py web --base HEAD^1
    python3 scripts/ci_first_tests.py python --base HEAD^1 --list

This only brings an answer forward. The complete suites run beside it, include these
same tests, and still decide the pull request. The web group adds `tests/repo`, the
rules of the repository, which are cheap and are what changes break most often.
"""

import argparse
import re
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

from ci_selection import changed_paths, suite_of

ROOT = Path(__file__).resolve().parents[1]
WEB_TEST = re.compile(r"^frontend/((?:src|tests/repo)/.*\.(?:test|spec)\.tsx?)$")
WEB_RULES = "tests/repo"
PYTEST_COLLECTED_NOTHING = 5


def python_tests(changed: Iterable[str], root: Path = ROOT) -> list[str]:
    """The edited backend test files a suite collects, relative to `backend/`."""
    return sorted(
        path.removeprefix("backend/")
        for path in set(changed)
        if suite_of(path) is not None and (root / path).is_file()
    )


def web_tests(changed: Iterable[str], root: Path = ROOT) -> list[str]:
    """The repository rules, then the edited test files outside them."""
    edited = sorted(
        found[1]
        for path in set(changed)
        if (found := WEB_TEST.match(path)) and (root / path).is_file()
    )
    return [
        WEB_RULES,
        *(path for path in edited if not path.startswith(f"{WEB_RULES}/")),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("group", choices=("python", "web"))
    parser.add_argument("--base", required=True, help="the commit a change is from")
    parser.add_argument("--list", action="store_true", help="print and run nothing")
    arguments = parser.parse_args()
    changed = changed_paths(arguments.base)
    if arguments.group == "web":
        targets = web_tests(changed)
        command = ["pnpm", "exec", "vitest", "run", *targets]
    else:
        targets = python_tests(changed)
        command = ["./scripts/test.sh", "pr", *targets, "-q"]
    if arguments.list:
        print(*targets, sep="\n")
        return 0
    if not targets:
        print("This change edits no backend test.")
        return 0
    directory = "frontend" if arguments.group == "web" else "backend"
    status = subprocess.run(command, cwd=ROOT / directory).returncode
    if arguments.group == "python" and status == PYTEST_COLLECTED_NOTHING:
        print("Every edited test needs a service or a longer lane than this one.")
        return 0
    return status


if __name__ == "__main__":
    sys.exit(main())
