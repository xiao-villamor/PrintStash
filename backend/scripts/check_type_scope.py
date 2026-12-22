"""Fail when a change stops type checking a file that still exists.

    uv run --locked python scripts/check_type_scope.py --base origin/main

A registry entry can be deleted and every checker stays green, having checked
less. This compares each registry with the one at the base commit. A deleted
module leaves with its entry, and a renamed one must be registered under its
new name. Nothing here lists files by hand.
"""

import argparse
import subprocess
import sys
from pathlib import Path, PurePosixPath

from type_selection import PYTHON_SUFFIXES, SelectionError, read_entries

REGISTRIES = (
    "backend/pyrightconfig.json",
    "backend/ty-required.json",
    "backend/packages/printstash-core/pyproject.toml",
)


def git(root: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *arguments],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def tracked(root: Path, commit: str) -> set[str]:
    listing = git(root, "ls-tree", "-r", "-z", "--name-only", commit)
    return set(listing.split("\0")) - {""}


def covered(registry: str, entries: list[str], files: set[str]) -> set[str]:
    """The tracked Python files under any entry, which is relative to its registry."""
    folder = PurePosixPath(registry).parent
    roots = {folder / entry for entry in entries}
    return {
        file
        for file in files
        if file.endswith(PYTHON_SUFFIXES)
        and not roots.isdisjoint({path := PurePosixPath(file), *path.parents})
    }


def coverage(root: Path, commit: str, registry: str, files: set[str]) -> set[str]:
    if registry not in files:
        return set()
    text = git(root, "show", f"{commit}:{registry}")
    return covered(registry, read_entries(registry, text), files)


def renames(root: Path, base: str) -> dict[str, str]:
    fields = git(
        root, "diff", "-z", "-M", "--diff-filter=R", "--name-status", base, "HEAD"
    ).split("\0")[:-1]
    return dict(zip(fields[1::3], fields[2::3], strict=True))


def main() -> None:
    parser = argparse.ArgumentParser(description="Keep type-checked files checked.")
    parser.add_argument("--base", required=True, help="commit to compare HEAD with")
    base = parser.parse_args().base
    try:
        root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").strip())
        before, after = tracked(root, base), tracked(root, "HEAD")
        moved = renames(root, base)
        lost = [
            (registry, file)
            for registry in REGISTRIES
            for file in sorted(
                {moved.get(old, old) for old in coverage(root, base, registry, before)}
                & after - coverage(root, "HEAD", registry, after)
            )
        ]
    except subprocess.CalledProcessError as error:
        parser.error(error.stderr.strip())
    except SelectionError as error:
        parser.error(str(error))
    for registry, file in lost:
        print(f"{registry} no longer covers {file}")
    sys.exit(bool(lost))


if __name__ == "__main__":
    main()
