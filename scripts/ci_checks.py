"""Run one group of static checks at the same time and report every failure.

    python3 scripts/ci_checks.py python --base HEAD^1
    python3 scripts/ci_checks.py web

Each check is an ordinary command that also runs by hand. A failure prints its complete
output and the command that repeats it. One failure never hides another, and the group
fails when any check does.
"""

import argparse
import shlex
import subprocess
import sys
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
BASE = "{base}"


class Check(NamedTuple):
    name: str
    directory: str
    commands: tuple[str, ...]
    """They run in order and stop at the first that fails."""


class Result(NamedTuple):
    check: Check
    status: int
    output: str
    seconds: float


COMMENT_TOOLS = (
    "uv run --no-project --python 3.14"
    " --with-requirements scripts/comment-requirements.txt python"
)


def _ratchet(name: str, script: str) -> Check:
    """A ratchet with its own tests, over the syntax trees of the whole repository."""
    return Check(
        name,
        ".",
        (
            f"{COMMENT_TOOLS} scripts/test_{script}",
            f"{COMMENT_TOOLS} scripts/{script} --base {BASE}",
        ),
    )


GROUPS: dict[str, tuple[Check, ...]] = {
    "python": (
        _ratchet("New code comments", "check_comments.py"),
        _ratchet("Long files and functions", "check_sizes.py"),
        _ratchet("React effects in screens", "check_effects.py"),
        Check(
            "Merged Alembic revisions",
            "backend",
            (f"uv run --locked python scripts/check_migrations.py --base {BASE}",),
        ),
        Check(
            "Type-checked files stay checked",
            "backend",
            (f"uv run --locked python scripts/check_type_scope.py --base {BASE}",),
        ),
        Check(
            "Private names stay in their module",
            "backend",
            (f"uv run --locked python scripts/architecture.py --base {BASE}",),
        ),
        Check(
            "Optional dependency boundary",
            "backend",
            ("bash ../scripts/check_optional_dependencies.sh",),
        ),
        Check("Ruff", "backend", ("uv run ruff check app/ tests/",)),
        Check(
            "Ruff format",
            "backend",
            (
                "uv run ruff format --check app/core app/db app/schemas"
                " packages/printstash-core/src",
            ),
        ),
        Check("Declared dependencies", "backend", ("uv run deptry app/",)),
        Check(
            "Pyright",
            "backend",
            ("uv run --locked python scripts/check_pyright.py",),
        ),
        Check(
            "ty",
            "backend",
            (
                "env UV_PROJECT_ENVIRONMENT=.venv-ty uv run --locked --extra dev"
                " --extra full --extra gpu python scripts/check_ty.py --required",
            ),
        ),
    ),
    "web": (
        Check("Format", "frontend", ("pnpm format:check",)),
        Check("Lint", "frontend", ("pnpm exec oxlint --deny-warnings",)),
        Check("Lint with types", "frontend", ("pnpm lint:types",)),
        Check("Types", "frontend", ("pnpm typecheck",)),
        Check(
            "Build and startup budget",
            "frontend",
            ("pnpm exec vite build", "pnpm budget:startup"),
        ),
    ),
}


def command_line(check: Check, base: str) -> str:
    """What to type at the root of the repository to repeat a check."""
    steps = [command.replace(BASE, shlex.quote(base)) for command in check.commands]
    if check.directory != ".":
        steps.insert(0, f"cd {check.directory}")
    return " && ".join(steps)


def run(check: Check, base: str, root: Path = ROOT) -> Result:
    started = time.monotonic()
    finished = subprocess.run(
        ["bash", "-c", command_line(check, base)],
        cwd=root,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    return Result(
        check, finished.returncode, finished.stdout, time.monotonic() - started
    )


def run_all(
    checks: Iterable[Check], base: str, root: Path = ROOT, at_once: int | None = None
) -> list[Result]:
    """Every result, in the order the checks finish. A failure prints as it happens, so a
    check that hangs until the job ends hides no other."""
    checks = tuple(checks)
    if not checks:
        raise ValueError("no checks to run")
    results = []
    with ThreadPoolExecutor(at_once or len(checks)) as pool:
        for future in as_completed(
            [pool.submit(run, check, base, root) for check in checks]
        ):
            result = future.result()
            announce(result, base)
            results.append(result)
    return results


def announce(result: Result, base: str) -> None:
    word = "FAILED" if result.status else "ok"
    print(f"{word:6} {result.seconds:5.1f}s  {result.check.name}", flush=True)
    if not result.status:
        return
    again = command_line(result.check, base)
    print(f"===== {result.check.name} (exit {result.status}) =====")
    print(result.output.rstrip())
    print(f"Repeat it: {again}")
    print(f"::error title={result.check.name}::{again}\n", flush=True)


def exit_status(results: Iterable[Result]) -> int:
    failed = [result.check.name for result in results if result.status]
    if failed:
        print(f"Failed: {', '.join(failed)}")
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("group", choices=GROUPS)
    parser.add_argument("--base", default="HEAD^1", help="the commit a change is from")
    arguments = parser.parse_args()
    return exit_status(run_all(GROUPS[arguments.group], arguments.base))


if __name__ == "__main__":
    sys.exit(main())
