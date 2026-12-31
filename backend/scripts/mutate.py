"""Break a module on purpose and show which breakages its tests let through.

    uv run --with mutmut==3.10.0 python scripts/mutate.py \\
        app/modules/identity/share.py -- tests/integration/modules/identity/test_share.py
    uv run --with mutmut==3.10.0 python scripts/mutate.py \\
        packages/printstash-core/src/printstash_core/files/archives.py -- \\
        packages/printstash-core/tests/files

Each survivor is one edit to the module that every named test still accepts. A
survivor that changes what a caller sees is a missing assertion. One that only
changes the wording of an internal message, or nothing at all, is not.

It works in a private copy, so the checkout stays as it is. It judges only the
tests it is given: a line none of them runs is counted, not listed.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
CORE = Path("packages/printstash-core")
MISSED = ("survived", "no tests")


class SelectionError(ValueError):
    """The named module or tests cannot be mutated together."""


@dataclass(frozen=True)
class Project:
    """One package with its own sources, tests and pytest configuration."""

    root: Path
    sources: str

    def relative(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()


def project_of(path: Path) -> Project:
    if path.is_relative_to(CORE):
        return Project(CORE, "src")
    return Project(Path(), "app")


def select(module: str, tests: Sequence[str], backend: Path) -> tuple[Project, str]:
    """Return mutmut's configuration for ``module`` judged by ``tests``."""
    target = Path(module)
    project = project_of(target)
    if target.suffix != ".py" or not (backend / target).is_file():
        raise SelectionError(f"not a Python module: {module}")
    if not target.is_relative_to(project.root / project.sources):
        raise SelectionError(f"not production code: {module}")
    for test in tests:
        if not (backend / test).exists():
            raise SelectionError(f"no such tests: {test}")
        if project_of(Path(test)) != project:
            raise SelectionError(f"tests of another package: {test}")
    chosen = [project.relative(Path(test)) for test in tests]
    known = {project.sources, "tests", "pyproject.toml", "uv.lock"}
    beside = sorted(
        entry.name
        for entry in (backend / project.root).iterdir()
        if entry.name not in known and not entry.name.startswith(".")
    )
    options = {
        "source_paths": [project.sources],
        "only_mutate": [project.relative(target)],
        "pytest_add_cli_args_test_selection": chosen,
        "also_copy": beside,
    }
    lines = ["[mutmut]"]
    for option, values in options.items():
        lines += [f"{option} =", *(f"    {value}" for value in values)]
    return project, "\n".join(lines) + "\n"


def copy_checkout(backend: Path, destination: Path) -> None:
    """Copy what git would track, including edits that are not committed yet."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=backend,
        capture_output=True,
        check=True,
        text=True,
    ).stdout
    for name in filter(None, listed.split("\0")):
        source = backend / name
        if source.is_file():
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def missed(results: str) -> dict[str, list[str]]:
    """Group the mutants no test noticed by how they got away."""
    found: dict[str, list[str]] = {kind: [] for kind in MISSED}
    for line in results.splitlines():
        name, _, state = line.strip().rpartition(": ")
        if state in found:
            found[state].append(name)
    return found


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("module", help="production module, relative to backend/")
    parser.add_argument("tests", nargs="+", help="tests that should defend it")
    parser.add_argument("--jobs", type=int, default=2, help="parallel mutants")
    arguments = parser.parse_args(argv)
    try:
        project, config = select(arguments.module, arguments.tests, BACKEND)
    except SelectionError as error:
        parser.error(str(error))
    if shutil.which("mutmut") is None:
        parser.error(
            "mutmut is missing: start this with `uv run --with mutmut==3.10.0`"
        )

    with tempfile.TemporaryDirectory(prefix="mutate-") as scratch:
        copy = Path(scratch) / "backend"
        copy_checkout(BACKEND, copy)
        root = copy / project.root
        (root / "setup.cfg").write_text(config)

        def mutmut(*command: str) -> str:
            done = subprocess.run(
                ["mutmut", *command],
                cwd=root,
                env={**os.environ, "PYTEST_ADDOPTS": "-p no:randomly"},
                capture_output=True,
                text=True,
            )
            if done.returncode:
                sys.stderr.write((done.stdout + done.stderr)[-4000:])
                raise SystemExit(f"mutmut {command[0]} failed")
            return done.stdout

        mutmut("run", "--max-children", str(arguments.jobs))
        found = missed(mutmut("results"))
        for name in found["survived"]:
            print(mutmut("show", name))
    print(f"{len(found['survived'])} survived, {len(found['no tests'])} never ran")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
