"""Reject files over 1,500 lines and functions over 150 that a change adds or grows.

    python scripts/check_sizes.py --base "$(git merge-base origin/main HEAD)"
    python scripts/check_sizes.py --list

The second form prints everything over a limit today. No list is tracked: the
base commit is the list, so shortening code needs no bookkeeping, two changes
never edit the same record, and the lower size becomes the new ceiling once it
is merged.

What is already over its limit may grow by 10 lines per change, so a small fix
needs no refactor. Successive changes can add up. Crossing a limit gets no
allowance. A long function or file may move or be renamed: it takes the place of
one the same change removes, with the same allowance. A move must retain at
least 75% of the larger count of adjacent nonblank line pairs, ignoring outer
whitespace. Counting repetitions preserves local order without a sequence diff.
A substantial rewrite or a lack of pairs counts as new.

Tests are out of scope, as are the generated and vendored files that
check_comments.py excludes.
"""

import argparse
import re
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cached_property
from itertools import pairwise

from check_comments import excluded, git, language, tree
from tree_sitter_language_pack import get_parser

ROOTS = (
    "backend/app/",
    "backend/packages/printstash-core/src/printstash_core/",
    "frontend/src/",
    "frontend/packages/domain/src/",
    "frontend/packages/ui/src/",
    "browser-extension/",
)
LANGUAGES = {"python", "typescript", "tsx", "javascript"}
TEST = re.compile(r"/(?:__tests__|test-support)/|\.(?:test|spec)\.\w+$")
FILE_LIMIT = 1500
FUNCTION_LIMIT = 150
ALLOWANCE = 10
MOVE_THRESHOLD = 0.75
FUNCTIONS = {
    "function_definition",
    "function_declaration",
    "generator_function_declaration",
    "function_expression",
    "generator_function",
    "arrow_function",
    "method_definition",
}
CLASSES = {"class_definition", "class_declaration", "class"}
BINDINGS = {
    "variable_declarator": "name",
    "public_field_definition": "name",
    "field_definition": "property",
    "pair": "key",
    "assignment_expression": "left",
}
ADVICE = {
    "file": "Move a responsibility to its own module before adding more.",
    "function": "Extract a step with its own name before adding more.",
}


def measured(path):
    return (
        path.startswith(ROOTS)
        and language(path) in LANGUAGES
        and not TEST.search(path)
        and not excluded(path)
    )


def name_of(node):
    """The function's own name, else what it is assigned to or passed to."""
    if own := node.child_by_field_name("name"):
        return own.text.decode()
    callee = None
    parent = node.parent
    while parent and parent.type not in FUNCTIONS | CLASSES | {"statement_block"}:
        if field := BINDINGS.get(parent.type):
            return parent.child_by_field_name(field).text.decode()
        if parent.type == "call_expression" and callee is None:
            called = parent.child_by_field_name("function")
            callee = (called.child_by_field_name("property") or called).text.decode()
        parent = parent.parent
    return f"{callee or 'anonymous'}()"


def functions(path, source):
    """Yield (qualified name, first line, length) for each function."""
    pending = [(get_parser(language(path)).parse(source).root_node, "")]
    while pending:
        node, scope = pending.pop()
        if node.type in FUNCTIONS | CLASSES and node.is_named:
            scope = f"{scope}.{name_of(node)}".lstrip(".")
            if node.type in FUNCTIONS:
                first, last = node.start_point.row + 1, node.end_point.row + 1
                yield scope, first, last - first + 1
        pending.extend((child, scope) for child in node.named_children)


@dataclass
class Entry:
    size: int
    place: str
    pairs: Counter[tuple[bytes, bytes]]

    @cached_property
    def pair_count(self):
        return self.pairs.total()

    def similarity(self, other):
        total = max(self.pair_count, other.pair_count)
        if not total or min(self.pair_count, other.pair_count) < MOVE_THRESHOLD * total:
            return 0
        return (self.pairs & other.pairs).total() / total


def line_pairs(lines):
    return Counter(pairwise(line for raw in lines if (line := raw.strip())))


def measure(ref, paths):
    """Sizes by identity, with a printable place for each.

    Functions sharing a qualified name are told apart by length rank, so a
    short one added above a long one does not look like growth.
    """
    files, routines = {}, {}
    for path in paths:
        source = git("cat-file", "blob", f"{ref}:{path}")
        lines = source.split(b"\n")
        size = len(lines) - (lines[-1] == b"")
        files[path] = Entry(
            size, path, line_pairs(lines) if size > FILE_LIMIT else Counter()
        )
        named = defaultdict(list)
        for name, line, length in functions(path, source):
            named[name].append((length, line))
        for name, found in named.items():
            for rank, (length, line) in enumerate(sorted(found, reverse=True)):
                pairs = (
                    line_pairs(lines[line - 1 : line - 1 + length])
                    if length > FUNCTION_LIMIT
                    else Counter()
                )
                routines[path, name, rank] = Entry(
                    length, f"{path}:{line}: {name}", pairs
                )
    return {"file": files, "function": routines}


def ceiling(earlier, limit):
    """The most lines something of an earlier size may reach in one change."""
    return earlier + ALLOWANCE if earlier > limit else limit


def claim_move(target, eligible, claims, seen):
    """Reassign earlier matches when only one origin can cover this target."""
    for origin in eligible[target]:
        if origin in seen:
            continue
        seen.add(origin)
        if origin not in claims or claim_move(claims[origin], eligible, claims, seen):
            claims[origin] = target
            return True
    return False


def growth(before, after, limit):
    """Yield (entry, earlier entry, most allowed) for each entry over its ceiling."""
    freed = {
        key: entry
        for key, entry in before.items()
        if entry.size > limit and key not in after
    }
    eligible = {}
    claims = {}
    for key, entry in sorted(after.items(), key=lambda item: -item[1].size):
        if entry.size <= limit:
            break
        earlier = before.get(key)
        allowed = ceiling(earlier.size, limit) if earlier else limit
        if earlier is None and freed:
            eligible[key] = []
            for origin, old in freed.items():
                if entry.similarity(old) < MOVE_THRESHOLD:
                    continue
                maximum = ceiling(old.size, limit)
                if entry.size <= maximum:
                    eligible[key].append(origin)
                elif origin not in claims:
                    allowed = max(allowed, maximum)
            if claim_move(key, eligible, claims, set()):
                continue
        if entry.size > allowed:
            yield entry, earlier, allowed


def tracked(ref):
    names = git("ls-tree", "-r", "-z", "--full-tree", "--name-only", ref, "--", *ROOTS)
    return {path for path in names.decode().split("\0")[:-1] if measured(path)}


def check(base, head):
    base, head = tree(base), tree(head)
    changed = set(
        git("diff", "--name-only", "--no-renames", "-z", base, head)
        .decode()
        .split("\0")
    )
    before = measure(base, sorted(changed & tracked(base)))
    after = measure(head, sorted(changed & tracked(head)))
    failed = False
    for kind, limit in (("file", FILE_LIMIT), ("function", FUNCTION_LIMIT)):
        for entry, earlier, allowed in growth(before[kind], after[kind], limit):
            failed = True
            origin = f"was {earlier.size}" if earlier else "new"
            print(
                f"{entry.place}: {kind} of {entry.size} lines, {origin}, may reach {allowed}. "
                f"{ADVICE[kind]}"
            )
    return int(failed)


def inventory(head):
    head = tree(head)
    sizes = measure(head, sorted(tracked(head)))
    for kind, limit in (("file", FILE_LIMIT), ("function", FUNCTION_LIMIT)):
        over = [entry for entry in sizes[kind].values() if entry.size > limit]
        print(f"{len(over)} {kind}s over {limit} lines")
        for entry in sorted(over, key=lambda item: (-item.size, item.place)):
            print(f"{entry.size:6} {entry.place}")
    return 0


if __name__ == "__main__":
    cli = argparse.ArgumentParser(
        description="Reject oversized files and functions between Git trees."
    )
    action = cli.add_mutually_exclusive_group(required=True)
    action.add_argument("--base", help="Reject growth relative to this Git tree")
    action.add_argument("--list", action="store_true", help="List what is over a limit")
    cli.add_argument("--head", default="HEAD")
    args = cli.parse_args()
    try:
        sys.exit(inventory(args.head) if args.list else check(args.base, args.head))
    except subprocess.CalledProcessError:
        cli.error(
            "Git could not read the commits to compare. Fetch them: "
            "`git fetch origin main` locally, `fetch-depth: 2` in a CI checkout."
        )
