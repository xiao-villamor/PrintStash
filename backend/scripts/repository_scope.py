"""Measure committed application type selections and import boundaries as JSON."""

import argparse
import json
import subprocess
from pathlib import Path

from architecture import boundaries_at, module_name, owner
from check_type_scope import (
    APP_REGISTRIES,
    APPLICATION,
    coverage,
    escapes_at,
    git,
    tracked,
)
from type_selection import PYTHON_SUFFIXES, SelectionError


def escapes_by_owner(
    root: Path, commit: str, files: set[str]
) -> dict[str, dict[str, int]]:
    owners: dict[str, dict[str, int]] = {}
    for path, counts in escapes_at(root, commit, files).items():
        if not (counts.any or counts.ignores):
            continue
        name = owner(module_name(root / path, root / "backend"))
        row = owners.setdefault(name, {"any": 0, "ignores": 0, "files": 0})
        row["any"] += counts.any
        row["ignores"] += counts.ignores
        row["files"] += 1
    return owners


def snapshot(root: Path, ref: str, *, unselected: bool, escapes: bool = False) -> dict:
    try:
        commit = git(
            root, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"
        ).strip()
    except subprocess.CalledProcessError as error:
        raise ValueError(f"Unknown commit {ref!r}. Fetch its history first.") from error
    files = tracked(root, commit)
    app = {
        file
        for file in files
        if file.startswith(f"{APPLICATION}/") and file.endswith(PYTHON_SUFFIXES)
    }
    for registry in APP_REGISTRIES:
        if registry not in files:
            raise ValueError(f"{commit} lacks {registry}")
    pyright, ty = (
        app & coverage(root, commit, registry, files) for registry in APP_REGISTRIES
    )
    selected = pyright | ty
    imports = boundaries_at(root / "backend", commit)
    return {
        "commit": commit,
        "types": {
            "files": len(app),
            "pyright": len(pyright),
            "ty": len(ty),
            "both": len(pyright & ty),
            "selected": len(selected),
            "unselected": len(app - selected),
        },
        "architecture": {
            "private_uses": len(imports.private),
            "mutual_owner_pairs": len(imports.pairs),
        },
        **({"unselected_paths": sorted(app - selected)} if unselected else {}),
        **({"type_escapes": escapes_by_owner(root, commit, app)} if escapes else {}),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("commits", nargs="*", default=["HEAD"])
    parser.add_argument(
        "--unselected", action="store_true", help="list paths outside both type checks"
    )
    parser.add_argument(
        "--escapes", action="store_true", help="count Any uses and ignores per owner"
    )
    args = parser.parse_args()
    try:
        root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").strip())
        snapshots = [
            snapshot(root, ref, unselected=args.unselected, escapes=args.escapes)
            for ref in args.commits
        ]
    except subprocess.CalledProcessError as error:
        parser.error(error.stderr.strip())
    except (SelectionError, SyntaxError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps({"schema_version": 1, "snapshots": snapshots}))


if __name__ == "__main__":
    main()
