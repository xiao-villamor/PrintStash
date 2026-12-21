"""Run ty over the files CI requires, the ones Pyright checks, or explicit paths.

    uv run --locked python scripts/check_ty.py --required
    uv run --locked python scripts/check_ty.py
    uv run --locked python scripts/check_ty.py app/modules/printing/dispatch_leases.py

--required reads ty-required.json, reports warnings and fails only on errors.
The other forms are diagnostics and return the exit status of ty unchanged.

Imports are analyzed for their types, but only selected files report diagnostics.
ty accepts an empty directory as a clean result, so this command refuses any
entry that selects no Python file before starting it.
"""

import argparse
import json
import os
import sys
from pathlib import Path

PYRIGHT_CONFIG = Path("pyrightconfig.json")
REQUIRED_CONFIG = Path("ty-required.json")
UNSUPPORTED_SETTINGS = ("exclude", "extends", "ignore")


class SelectionError(Exception):
    pass


def configured_entries(config: Path) -> list[str]:
    try:
        settings = json.loads(config.read_text(encoding="utf-8"))
    except ValueError as error:
        raise SelectionError(f"{config}: {error}") from error
    if not isinstance(settings, dict):
        raise SelectionError(f"{config} must contain a JSON object")
    unsupported = [key for key in UNSUPPORTED_SETTINGS if key in settings]
    if unsupported:
        raise SelectionError(f"{config} uses {', '.join(unsupported)}")
    entries = settings.get("include", [])
    if not isinstance(entries, list) or not all(
        isinstance(item, str) for item in entries
    ):
        raise SelectionError(f"{config} requires an array of paths in include")
    return entries


def select(entries: list[str]) -> list[str]:
    if not entries:
        raise SelectionError("the selection is empty")
    selected: set[str] = set()
    for entry in entries:
        path = Path(entry)
        if not entry or not path.exists():
            raise SelectionError(f"{entry!r} does not exist")
        candidates = path.rglob("*") if path.is_dir() else [path]
        files = {
            str(file)
            for file in candidates
            if file.suffix in {".py", ".pyi"} and file.is_file()
        }
        if not files:
            raise SelectionError(f"{entry!r} contains no Python files")
        selected |= files
    return sorted(selected)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ty over an explicit selection.")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument(
        "--required",
        action="store_true",
        help=f"check include in {REQUIRED_CONFIG}, failing on errors but not warnings",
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
    except (OSError, SelectionError) as error:
        parser.error(str(error))
    print(f"Selected {len(files)} files", file=sys.stderr, flush=True)
    command = [sys.executable, "-m", "ty", "check", "--output-format", "concise"]
    if arguments.required:
        command.append("--exit-zero-on-warning")
    os.execv(sys.executable, [*command, "--", *files])


if __name__ == "__main__":
    main()
