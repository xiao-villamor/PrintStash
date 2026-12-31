"""Run ty over the files CI requires, the ones Pyright checks, or explicit paths.

    uv run --locked --extra dev --extra full --extra gpu python scripts/check_ty.py --required
    uv run --locked python scripts/check_ty.py
    uv run --locked python scripts/check_ty.py app/modules/printing/dispatch_leases.py

--required reads ty-required.json, reports warnings and fails only on errors.
A discarded coroutine and an argument Pydantic would silently drop are errors
there: both leave code that looks right and does nothing. It refuses to start
under a ty configuration that could silence an error, which --error does not undo.
The other forms are diagnostics and return the exit status of ty unchanged.

Imports are analyzed for their types, but only selected files report diagnostics.
ty accepts an empty directory as a clean result, so this command refuses any
entry that selects no Python file before starting it.
"""

import argparse
import os
import subprocess
import sys
import tomllib
from pathlib import Path

from type_selection import SelectionError, configured_entries, select

PYRIGHT_CONFIG = Path("pyrightconfig.json")
REQUIRED_CONFIG = Path("ty-required.json")
BLOCKING_WARNINGS = ("unused-coroutine", "pydantic-discarded-extra-argument")
SUPPORTED_SETTINGS = {"environment"}


def require_rules(rules: tuple[str, ...]) -> None:
    """ty only warns about a rule it does not know, and would then check nothing."""
    for rule in rules:
        known = subprocess.run(
            [sys.executable, "-m", "ty", "explain", "rule", rule],
            capture_output=True,
            text=True,
        )
        if known.returncode:
            raise SelectionError(known.stderr.strip())
        if known.stdout.splitlines()[:1] != [f"# {rule}"]:
            raise SelectionError(f"ty no longer calls a rule {rule!r}")


def refuse_silencing(project: Path) -> None:
    """ty also obeys the configuration of a folder above the project."""
    for folder in (project, *project.parents):
        if (folder / "ty.toml").exists():
            raise SelectionError(f"{folder / 'ty.toml'} is not supported")
        settings = folder / "pyproject.toml"
        if not settings.exists():
            continue
        try:
            tool = tomllib.loads(settings.read_text(encoding="utf-8")).get("tool", {})
        except ValueError as error:
            raise SelectionError(f"{settings}: {error}") from error
        if unsupported := sorted(tool.get("ty", {}).keys() - SUPPORTED_SETTINGS):
            raise SelectionError(
                f"{settings} uses tool.ty.{unsupported[0]}, which can silence an "
                "error: remove it"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ty over an explicit selection.")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument(
        "--required",
        action="store_true",
        help=f"check include in {REQUIRED_CONFIG}, failing on errors but not other warnings",
    )
    selection.add_argument(
        "paths",
        nargs="*",
        help=f"files or directories; defaults to include in {PYRIGHT_CONFIG}",
    )
    arguments = parser.parse_args()
    config = REQUIRED_CONFIG if arguments.required else PYRIGHT_CONFIG
    try:
        files = select(arguments.paths or configured_entries(config))
        if arguments.required:
            refuse_silencing(Path.cwd())
            require_rules(BLOCKING_WARNINGS)
    except (OSError, SelectionError) as error:
        parser.error(str(error))
    print(f"Selected {len(files)} files", file=sys.stderr, flush=True)
    command = [sys.executable, "-m", "ty", "check", "--output-format", "concise"]
    if arguments.required:
        command.append("--exit-zero-on-warning")
        for rule in BLOCKING_WARNINGS:
            command += ["--error", rule]
    os.execv(sys.executable, [*command, "--", *files])


if __name__ == "__main__":
    main()
