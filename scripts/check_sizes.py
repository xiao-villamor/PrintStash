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
one the same change removes, with the same allowance. Tests are out of scope, as are
the generated and vendored files that check_comments.py excludes.
"""

import argparse
import re
import subprocess
import sys
from collections import defaultdict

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


def measure(ref, paths):
    """Sizes by identity, with a printable place for each.

    Functions sharing a qualified name are told apart by length rank, so a
    short one added above a long one does not look like growth.
    """
    files, routines, places = {}, {}, {}
    for path in paths:
        source = git("cat-file", "blob", f"{ref}:{path}")
        files[path] = source.count(b"\n") + (not source.endswith(b"\n"))
        places[path] = path
        named = defaultdict(list)
        for name, line, length in functions(path, source):
            named[name].append((length, line))
        for name, found in named.items():
            for rank, (length, line) in enumerate(sorted(found, reverse=True)):
                routines[path, name, rank] = length
                places[path, name, rank] = f"{path}:{line}: {name}"
    return {"file": files, "function": routines}, places


def ceiling(earlier, limit):
    """The most lines something of an earlier size may reach in one change."""
    return earlier + ALLOWANCE if earlier > limit else limit


def growth(before, after, limit):
    """Yield (key, size, earlier size, most allowed) for each entry over its ceiling."""
    freed = sorted(
        size for key, size in before.items() if size > limit and key not in after
    )
    for key, size in sorted(after.items(), key=lambda item: -item[1]):
        moved = key not in before and freed
        allowed = ceiling(freed[-1] if moved else before.get(key, 0), limit)
        if size > allowed:
            yield key, size, before.get(key), allowed
        elif moved and size > limit:
            freed.pop()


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
    before, _ = measure(base, sorted(changed & tracked(base)))
    after, places = measure(head, sorted(changed & tracked(head)))
    failed = False
    for kind, limit in (("file", FILE_LIMIT), ("function", FUNCTION_LIMIT)):
        for key, size, earlier, allowed in growth(before[kind], after[kind], limit):
            failed = True
            origin = f"was {earlier}" if earlier else "new"
            print(
                f"{places[key]}: {kind} of {size} lines, {origin}, may reach {allowed}. "
                f"{ADVICE[kind]}"
            )
    return int(failed)


def inventory(head):
    head = tree(head)
    sizes, places = measure(head, sorted(tracked(head)))
    for kind, limit in (("file", FILE_LIMIT), ("function", FUNCTION_LIMIT)):
        over = {key: size for key, size in sizes[kind].items() if size > limit}
        print(f"{len(over)} {kind}s over {limit} lines")
        for key in sorted(over, key=lambda key: (-over[key], places[key])):
            print(f"{over[key]:6} {places[key]}")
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
