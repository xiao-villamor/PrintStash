"""Reject a change that leaves more React effects in screens than it found.

    python scripts/check_effects.py --base "$(git merge-base origin/main HEAD)"
    python scripts/check_effects.py --list

An effect belongs to the hook that owns what it synchronises with: a listener, a
timer, an observer, a request or the viewer. Hooks live in a `use-*.ts` file and
are not counted. Everywhere else the total may only go down, so moving a screen
to another file is free and removing an effect lowers the ceiling once merged.

`--list` prints the files that still hold effects, the most first.
"""

import argparse
import re
import subprocess
import sys
from pathlib import PurePosixPath

from check_comments import git, tree
from check_sizes import TEST
from tree_sitter_language_pack import get_parser

ROOTS = ("frontend/src/", "frontend/packages/")
EFFECTS = {"useEffect", "useLayoutEffect", "useInsertionEffect"}
HOOK = re.compile(r"use-[\w-]+\.tsx?")
LANGUAGES = {".ts": "typescript", ".tsx": "tsx"}


def counted(path):
    name = PurePosixPath(path)
    return (
        path.startswith(ROOTS)
        and name.suffix in LANGUAGES
        and not TEST.search(path)
        and not HOOK.fullmatch(name.name)
    )


def effects(path, source):
    """The number of effects a file starts, called directly or through React."""
    found = 0
    pending = [
        get_parser(LANGUAGES[PurePosixPath(path).suffix]).parse(source).root_node
    ]
    while pending:
        node = pending.pop()
        if node.type == "call_expression":
            called = node.child_by_field_name("function")
            name = called.child_by_field_name("property") or called
            found += name.text.decode() in EFFECTS
        pending.extend(node.named_children)
    return found


def measure(ref, paths):
    return {
        path: count
        for path in paths
        if (count := effects(path, git("cat-file", "blob", f"{ref}:{path}")))
    }


def tracked(ref):
    names = git("ls-tree", "-r", "-z", "--full-tree", "--name-only", ref, "--", *ROOTS)
    return {path for path in names.decode().split("\0")[:-1] if counted(path)}


def check(base, head):
    base, head = tree(base), tree(head)
    changed = set(
        git("diff", "--name-only", "--no-renames", "-z", base, head)
        .decode()
        .split("\0")
    )
    before = measure(base, changed & tracked(base))
    after = measure(head, changed & tracked(head))
    extra = sum(after.values()) - sum(before.values())
    if extra <= 0:
        return 0
    for path, count in sorted(after.items()):
        if count > before.get(path, 0):
            print(f"{path}: {count} effects, was {before.get(path, 0)}")
    print(
        f"{extra} more than before. Calculate the value during render, act in the "
        "event handler, or move the effect to the use-*.ts hook that owns the "
        "listener, timer or request."
    )
    return 1


def inventory(head):
    head = tree(head)
    counts = measure(head, tracked(head))
    print(f"{sum(counts.values())} effects in {len(counts)} files")
    for path, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        print(f"{count:4} {path}")
    return 0


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="Reject new React effects in screens.")
    action = cli.add_mutually_exclusive_group(required=True)
    action.add_argument("--base", help="Reject additions relative to this Git tree")
    action.add_argument("--list", action="store_true", help="List remaining effects")
    cli.add_argument("--head", default="HEAD")
    args = cli.parse_args()
    try:
        sys.exit(inventory(args.head) if args.list else check(args.base, args.head))
    except subprocess.CalledProcessError:
        cli.error(
            "Git could not read the commits to compare. Fetch them: "
            "`git fetch origin main` locally, `fetch-depth: 2` in a CI checkout."
        )
