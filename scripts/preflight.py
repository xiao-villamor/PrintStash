"""Find in about a minute what would turn a push red, before pushing it.

    python3 scripts/preflight.py            # rules, ratchets, format, lint, edited tests
    python3 scripts/preflight.py --types    # also the type checks, which take minutes

It reads the commits since `origin/main` and runs only what they can break. The checks are
those of `scripts/ci_checks.py`, and the tests are the edited ones and the rules of the
repository, which a change breaks most often. CI still runs everything.

To run it before each push: `git config core.hooksPath .githooks`.
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from pathlib import Path

import heavy
from ci_checks import GROUPS, Check, exit_status, run_all
from ci_first_tests import WEB_RULES, python_tests, web_tests
from ci_selection import changed_paths

ROOT = Path(__file__).resolve().parents[1]
AT_ONCE = 4

SLOW = frozenset(
    {"Pyright", "ty", "Types", "Lint with types", "Build and startup budget"}
)
"""They take minutes on a shared host. CI answers them in about one."""

RULES = (
    "tests/repo/test_ci_selection.py::TestMap",
    "tests/repo/test_public_documentation.py",
    "tests/repo/test_workflow_guide.py",
)
"""Rules over the text of the whole repository, documentation included."""

PYTHON_RULES = (
    "tests/repo/test_forbidden_imports.py",
    "tests/repo/test_frontend_enums.py",
)
"""Rules that only Python code can break."""

TEST_RULES = ("tests/repo/test_test_hygiene.py",)
"""Rules over the text of every backend test."""

MAP_RULES = ("tests/repo/test_first_test.py",)
"""Rules over the workflows that `APP-MAP.md` lists."""

WEB_COMMAND = "pnpm exec vitest run --testTimeout=30000"
"""A rule that reads every file passes the usual five seconds on a busy host."""

FRONTEND_RULES = (
    "tests/repo/chart-and-electricity-consistency.test.ts",
    "tests/repo/cursor-policy.test.ts",
    "tests/repo/dependency-boundaries.test.ts",
    "tests/repo/design-consistency.test.ts",
    "tests/repo/effect-owners.test.ts",
    "tests/repo/explorer-inventory.test.ts",
    "tests/repo/feature-messages.test.ts",
    "tests/repo/i18n-coverage.test.ts",
    "tests/repo/native-dialogs.test.ts",
    "tests/repo/no-effect-derived-state.test.ts",
    "tests/repo/playwright-real-suites.test.ts",
    "tests/repo/suite-hygiene.test.ts",
    "tests/repo/test-entry-points.test.ts",
)
"""The rules of `frontend/tests/repo`. The other files there test tools."""


def _tests(name: str, directory: str, command: str, paths: list[str]) -> Check:
    return Check(name, directory, (f"{command} {shlex.join(paths)}",))


def plan(changed: list[str], *, types: bool = False, root: Path = ROOT) -> list[Check]:
    """The checks a change can fail."""
    web = any(path.startswith("frontend/") for path in changed)
    python = any(path.endswith((".py", ".toml", ".lock")) for path in changed)
    checks = [
        check
        for group, wanted in (("python", python), ("web", web))
        for check in GROUPS[group]
        if wanted and (types or check.name not in SLOW)
    ]
    if not python:
        checks += [
            c for c in GROUPS["python"] if c.commands[0].startswith("uv run --no")
        ]
    rules = [*RULES]
    if python:
        rules += PYTHON_RULES
    if any(path.startswith("backend/tests/") for path in changed):
        rules += TEST_RULES
    if "APP-MAP.md" in changed:
        rules += MAP_RULES
    checks.append(
        _tests(
            "Repository rules",
            "backend",
            "uv run pytest -q -n 3 --dist loadfile",
            rules,
        )
    )
    if edited := [test for test in python_tests(changed, root) if test not in rules]:
        checks.append(
            _tests("Edited backend tests", "backend", "./scripts/test.sh pr -q", edited)
        )
    if web:
        edited = [t for t in web_tests(changed, root) if t != WEB_RULES]
        edited += [
            path.removeprefix("frontend/")
            for path in changed
            if path.startswith(f"frontend/{WEB_RULES}/") and (root / path).is_file()
        ]
        paths = sorted({*FRONTEND_RULES, *edited})
        checks.append(
            _tests(
                "Frontend rules and edited tests",
                "frontend",
                WEB_COMMAND,
                paths,
            )
        )
    return checks


def _git(*arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout.strip()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--base", default="origin/main", help="what the branch starts from"
    )
    parser.add_argument("--types", action="store_true", help="add the slow type checks")
    parser.add_argument(
        "--list", action="store_true", help="print the checks and run none"
    )
    arguments = parser.parse_args()
    os.chdir(ROOT)
    base = _git("merge-base", arguments.base, "HEAD")
    changed = changed_paths(base)
    if not changed:
        print(f"No commit since {arguments.base}: nothing to check.")
        return 0
    checks = plan(changed, types=arguments.types)
    if arguments.list:
        print(*(check.name for check in checks), sep="\n")
        return 0
    if count := heavy.slots(os.environ, os.cpu_count() or 1):
        heavy.take(
            count, heavy.directory(os.environ), "preflight", heavy.PATIENCE_SECONDS
        )
        os.environ[heavy.HELD] = "1"
    if _git("status", "--porcelain", "--untracked-files=no"):
        print("Uncommitted edits: the ratchets compare commits and do not see them.")
    status = exit_status(run_all(checks, base, at_once=AT_ONCE))
    if not arguments.types and any(
        path.endswith((".py", ".ts", ".tsx")) for path in changed
    ):
        print("Types were not checked: CI does, or run this with --types.")
    return status


if __name__ == "__main__":
    sys.exit(main())
