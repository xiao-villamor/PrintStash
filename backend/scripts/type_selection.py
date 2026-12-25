"""Which Python files a type checker's registry covers.

A checker accepts a path that no longer exists, or a directory without Python
files, as a clean result. Every command that reads a registry goes through
here, so a selection that covers nothing is an error instead.
"""

import json
import tomllib
from pathlib import Path

PYTHON_SUFFIXES = (".py", ".pyi")
UNSUPPORTED_SETTINGS = (
    "exclude",
    "extends",
    "ignore",
    "executionEnvironments",
    "defineConstant",
)


class SelectionError(Exception):
    pass


def read_settings(name: str, text: str) -> dict:
    """The settings a registry holds: a JSON file, or ``tool.pyright`` in TOML."""
    try:
        settings = (
            tomllib.loads(text).get("tool", {}).get("pyright", {})
            if name.endswith(".toml")
            else json.loads(text)
        )
    except ValueError as error:
        raise SelectionError(f"{name}: {error}") from error
    if not isinstance(settings, dict):
        raise SelectionError(f"{name} must contain a JSON object")
    return settings


def read_entries(name: str, text: str) -> list[str]:
    settings = read_settings(name, text)
    unsupported = [key for key in UNSUPPORTED_SETTINGS if key in settings]
    if unsupported:
        raise SelectionError(f"{name} uses {', '.join(unsupported)}")
    entries = settings.get("include", [])
    if not isinstance(entries, list) or not all(
        isinstance(item, str) for item in entries
    ):
        raise SelectionError(f"{name} requires an array of paths in include")
    return entries


def configured_entries(config: Path) -> list[str]:
    return read_entries(str(config), config.read_text(encoding="utf-8"))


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
            if file.suffix in PYTHON_SUFFIXES and file.is_file()
        }
        if not files:
            raise SelectionError(f"{entry!r} contains no Python files")
        selected |= files
    return sorted(selected)
