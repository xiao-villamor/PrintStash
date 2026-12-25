"""Fail when a change leaves the application less type checked than before.

    uv run --locked python scripts/check_type_scope.py --base $(git merge-base origin/main HEAD)

A registry entry can be deleted and every checker stays green, having checked
less. This compares each registry with the one at the base commit. A deleted
module leaves with its entry, and a renamed one must be registered under its
new name. Every new application path must enter at least one required check.

The settings answer to the same comparison: a mode, a rule or a boolean that
reveals errors may become stricter, and never laxer.

Each application owner can reduce its uses of ``Any`` and its ignore comments
or move them between files. A renamed file keeps its previous counts at the
destination. Removing an escape in one owner cannot pay for one in another.
"""

import argparse
import subprocess
import sys
from collections import Counter
from io import BytesIO
from pathlib import Path, PurePosixPath

from architecture import module_name, owner
from type_escapes import Escapes, escapes
from type_selection import PYTHON_SUFFIXES, SelectionError, read_entries, read_settings
from type_strictness import lowered

APPLICATION = "backend/app"
APP_REGISTRIES = (
    "backend/pyrightconfig.json",
    "backend/ty-required.json",
)
REGISTRIES = (
    *APP_REGISTRIES,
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


def loosened(root: Path, base: str, registry: str) -> list[str]:
    before, after = (
        read_settings(registry, git(root, "show", f"{commit}:{registry}"))
        for commit in (base, "HEAD")
    )
    return lowered(registry, before, after)


def renames(root: Path, base: str) -> dict[str, str]:
    fields = git(
        root, "diff", "-z", "-M", "--diff-filter=R", "--name-status", base, "HEAD"
    ).split("\0")[:-1]
    return dict(zip(fields[1::3], fields[2::3], strict=True))


def escapes_at(root: Path, commit: str, files: set[str]) -> dict[str, Escapes]:
    if not files:
        return {}
    paths = sorted(files)
    batch = subprocess.run(
        ["git", "-C", str(root), "cat-file", "--batch", "-z"],
        input="".join(f"{commit}:{path}\0" for path in paths).encode(),
        capture_output=True,
        check=True,
    )
    stream = BytesIO(batch.stdout)
    found = {}
    for file in paths:
        header = stream.readline().split()
        if len(header) != 3 or header[1] != b"blob" or not header[2].isdigit():
            raise SelectionError(f"cannot read {file} at {commit}")
        source = stream.read(int(header[2]))
        if stream.read(1) != b"\n":
            raise SelectionError(f"incomplete blob for {file} at {commit}")
        try:
            found[file] = escapes(source.decode())
        except (SyntaxError, UnicodeDecodeError) as error:
            raise SelectionError(f"cannot read {file} at {commit}: {error}") from error
    return found


def application_owner(file: str) -> str:
    return owner(module_name(Path(file), Path("backend")))


def grown(what: str, before: dict[str, int], after: dict[str, int]) -> list[str]:
    """Report growth even when a different owner reduced the application total."""
    changes: Counter[str] = Counter()
    for file in before.keys() | after.keys():
        changes[application_owner(file)] += after.get(file, 0) - before.get(file, 0)
    increases = +changes
    if not increases:
        return []
    files = [
        f"{file}: {before.get(file, 0)} -> {count} {what}"
        for file, count in after.items()
        if count > before.get(file, 0) and application_owner(file) in increases
    ]
    if changes.total() > 0:
        return files + [f"{APPLICATION} gains {changes.total()} {what}"]
    return files + [
        f"{name} gains {increases[name]} {what}" for name in sorted(increases)
    ]


def new_escapes(
    root: Path, base: str, before: set[str], after: set[str], moved: dict[str, str]
) -> list[str]:
    changed = {
        file
        for file in git(
            root,
            "diff",
            "-z",
            "--no-renames",
            "--name-only",
            base,
            "HEAD",
            "--",
            APPLICATION,
        ).split("\0")
        if file.endswith(PYTHON_SUFFIXES)
    }
    old = {
        (moved[file] if moved.get(file) in changed else file): found
        for file, found in escapes_at(root, base, changed & before).items()
    }
    new = escapes_at(root, "HEAD", changed & after)
    return grown(
        "Any",
        {file: found.any for file, found in old.items()},
        {file: found.any for file, found in new.items()},
    ) + grown(
        "ignore comments",
        {file: found.ignores for file, found in old.items()},
        {file: found.ignores for file, found in new.items()},
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Keep the application type checked.")
    parser.add_argument("--base", required=True, help="commit to compare HEAD with")
    base = parser.parse_args().base
    try:
        root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").strip())
        before, after = tracked(root, base), tracked(root, "HEAD")
        moved = renames(root, base)
        selected = {
            registry: coverage(root, "HEAD", registry, after) for registry in REGISTRIES
        }
        lost = [
            (registry, file)
            for registry in REGISTRIES
            for file in sorted(
                {moved.get(old, old) for old in coverage(root, base, registry, before)}
                & after - selected[registry]
            )
        ]
        uncovered = {
            file
            for file in after - before
            if file.startswith(f"{APPLICATION}/")
            and file.endswith(PYTHON_SUFFIXES)
            and not any(file in selected[registry] for registry in APP_REGISTRIES)
        }
        laxer = [
            (registry, change)
            for registry in REGISTRIES
            if registry in before & after
            for change in loosened(root, base, registry)
        ]
        escaped = new_escapes(root, base, before, after, moved)
    except subprocess.CalledProcessError as error:
        parser.error(error.stderr.strip())
    except SelectionError as error:
        parser.error(str(error))
    for registry, file in lost:
        print(f"{registry} no longer covers {file}")
        if file in moved.values():
            print(f"Restore coverage for {file} in {registry} under its new name.")
    for file in sorted(uncovered - {file for _, file in lost}):
        print(
            f"{file} is unchecked: add {file.removeprefix('backend/')} to include "
            f"in {' or '.join(APP_REGISTRIES)}."
        )
    for registry, change in laxer:
        print(f"{registry} lowers {change}: restore the earlier level")
    for line in escaped:
        print(line)
    if escaped:
        print(
            "Give each new value the type it has: an existing model, a TypedDict, a "
            "Protocol, a TypeVar or an array type. Fix what an ignore comment hides. "
            f"Compare changes within each owner with mise run repo:scope -- --escapes {base} HEAD."
        )
    sys.exit(bool(lost or uncovered or laxer or escaped))


if __name__ == "__main__":
    main()
