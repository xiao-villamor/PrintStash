"""Static import contracts for product modules, including deferred imports.

This tool reads source only: importing the application would construct runtime
dependencies and would miss imports hidden inside functions. TYPE_CHECKING-only
edges are excluded from cycles but still checked for private implementation use.

Owner contracts compare owners rather than files: two owners can depend on each
other through unrelated files without any file-level cycle. Such a mutual
dependency is coupling evidence, not proof of an import-time cycle.

The recorded contracts above allow no private use between owners. Everywhere in
`app`, a name `_x` is private to the module that defines it, and a module or
package `_m` is private to the package that contains it. Other uses are a debt
that may only shrink:

    uv run python scripts/architecture.py --base "$(git merge-base origin/main HEAD)"
    uv run python scripts/architecture.py --list-private

The base commit is the record, so removing a use needs no bookkeeping. Private
members reached through a value rather than an import are not seen.
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping, Set
from dataclasses import dataclass
from pathlib import Path

# Owners that must never depend back on an owner within the listed scopes once
# that owner depends on them. Every relation named here is one-way today, so the
# contract needs no exceptions. Other mutual owners stay outside the contract
# until their dependency direction is resolved.
ONE_WAY_OWNERS: Mapping[str, tuple[str, ...]] = {
    "app.db": ("app.modules",),
    "app.modules.identity": ("app.modules",),
    "app.modules.media": ("app.modules.derivatives",),
    "app.modules.notifications": ("app.modules.administration",),
    "app.modules.storage": ("app.modules.library", "app.modules.backups"),
    "app.core": ("app.modules.library", "app.modules.storage"),
}
_KIND_STRENGTH = {"runtime": 0, "deferred": 1, "type": 2}


@dataclass(frozen=True, order=True)
class Dependency:
    source: str
    target: str
    symbol: str = ""
    runtime: bool = True
    deferred: bool = False

    @property
    def kind(self) -> str:
        """Type-only, deferred inside a function, or executed at import time."""
        if not self.runtime:
            return "type"
        return "deferred" if self.deferred else "runtime"

    @property
    def key(self) -> str:
        return f"{self.source} -> {self.target}"

    @property
    def private_key(self) -> str:
        return f"{self.key}.{self.symbol}"


def module_name(path: Path, root: Path) -> str:
    parts = path.relative_to(root).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def imports(
    source: str, name: str, *, package: bool = False, filename: str = "<unknown>"
) -> set[Dependency]:
    result: set[Dependency] = set()

    class Visitor(ast.NodeVisitor):
        runtime = True

        def __init__(self) -> None:
            self.aliases: dict[str, str] = {}
            self.depth = 0

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            previous = self.aliases.copy()
            self.depth += 1
            self.generic_visit(node)
            self.depth -= 1
            self.aliases = previous

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_If(self, node: ast.If) -> None:
            if ast.unparse(node.test) not in {"TYPE_CHECKING", "typing.TYPE_CHECKING"}:
                self.generic_visit(node)
                return
            previous = self.runtime
            self.runtime = False
            for child in node.body:
                self.visit(child)
            self.runtime = previous
            for child in node.orelse:
                self.visit(child)

        def visit_Import(self, node: ast.Import) -> None:
            for alias in node.names:
                result.add(
                    Dependency(name, alias.name, "", self.runtime, self.depth > 0)
                )
                self.aliases[alias.asname or alias.name.split(".")[0]] = (
                    alias.name if alias.asname else alias.name.split(".")[0]
                )

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            target = node.module or ""
            if node.level:
                parent = name if package else name.rpartition(".")[0]
                prefix = parent.split(".")[: len(parent.split(".")) - node.level + 1]
                target = ".".join([*prefix, *([target] if target else [])])
            for alias in node.names:
                result.add(
                    Dependency(name, target, alias.name, self.runtime, self.depth > 0)
                )
                self.aliases[alias.asname or alias.name] = f"{target}.{alias.name}"

        def visit_Attribute(self, node: ast.Attribute) -> None:
            parts = []
            value = node
            while isinstance(value, ast.Attribute):
                parts.append(value.attr)
                value = value.value
            if (
                isinstance(value, ast.Name)
                and value.id in self.aliases
                and (
                    (node.attr.startswith("_") and not node.attr.startswith("__"))
                    or (
                        name.startswith("app.api.")
                        and self.aliases[value.id].startswith("app.")
                    )
                )
            ):
                target = ".".join([self.aliases[value.id], *reversed(parts[1:])])
                result.add(
                    Dependency(name, target, node.attr, self.runtime, self.depth > 0)
                )
            self.generic_visit(node)

    Visitor().visit(ast.parse(source, filename))
    return result


def graph_for(dependencies: set[Dependency], modules: set[str]) -> dict[str, set[str]]:
    graph: dict[str, set[str]] = {name: set() for name in modules}
    for dependency in dependencies:
        if not dependency.runtime:
            continue
        target = f"{dependency.target}.{dependency.symbol}"
        if target not in modules:
            target = dependency.target
        if target in modules and target != dependency.source:
            graph[dependency.source].add(target)
    return graph


def cyclic_edges(graph: dict[str, set[str]]) -> set[str]:
    """Return edges within strongly connected groups, not downstream dependents."""
    counter = 0
    indices: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    active: set[str] = set()
    edges: set[str] = set()

    def visit(source: str) -> None:
        nonlocal counter
        indices[source] = low[source] = counter
        counter += 1
        stack.append(source)
        active.add(source)
        for target in graph[source]:
            if target not in indices:
                visit(target)
                low[source] = min(low[source], low[target])
            elif target in active:
                low[source] = min(low[source], indices[target])
        if low[source] != indices[source]:
            return
        group: set[str] = set()
        while True:
            target = stack.pop()
            active.remove(target)
            group.add(target)
            if target == source:
                break
        if len(group) > 1:
            edges.update(
                f"{member} -> {target}"
                for member in group
                for target in graph[member]
                if target in group
            )

    for name in graph:
        if name not in indices:
            visit(name)
    return edges


def owner(name: str) -> str:
    parts = name.split(".")
    if len(parts) >= 3 and parts[:2] == ["app", "modules"]:
        return ".".join(parts[:3])
    return ".".join(parts[:2])


def _owner_reference(dependency: Dependency) -> str:
    """Resolve `from app.modules import storage` to the storage owner."""
    if dependency.symbol and dependency.symbol != "*":
        return owner(f"{dependency.target}.{dependency.symbol}")
    return owner(dependency.target)


def _within(name: str, scope: str) -> bool:
    return name == scope or name.startswith(f"{scope}.")


def mutual_dependencies(
    dependencies: set[Dependency],
    files: Mapping[str, str],
    contracts: Mapping[str, tuple[str, ...]] = ONE_WAY_OWNERS,
) -> set[str]:
    """Report each edge that makes a one-way owner depend on its dependent.

    The reverse edge shown is the strongest existing evidence: runtime before
    deferred before type-only.
    """
    edges: dict[tuple[str, str], list[Dependency]] = defaultdict(list)
    for dependency in dependencies:
        target = _owner_reference(dependency)
        source = owner(dependency.source)
        if target.startswith("app.") and target != source:
            edges[source, target].append(dependency)

    def describe(dependency: Dependency) -> str:
        reference = ".".join(filter(None, [dependency.target, dependency.symbol]))
        path = files.get(dependency.source, dependency.source)
        return f"{path} imports {reference} [{dependency.kind}]"

    result: set[str] = set()
    for (source, target), forward in edges.items():
        reverse = edges.get((target, source))
        if not reverse or not any(
            _within(target, scope) for scope in contracts.get(source, ())
        ):
            continue
        evidence = min(reverse, key=lambda item: (_KIND_STRENGTH[item.kind], item))
        result.update(
            f"{source} -> {target} reverses {target} -> {source}: "
            f"{describe(dependency)}; reverse {describe(evidence)}"
            for dependency in forward
        )
    return result


def violations(dependencies: set[Dependency]) -> set[str]:
    return {
        dependency.private_key
        for dependency in dependencies
        if dependency.target.startswith("app.modules.")
        and owner(dependency.source) != owner(dependency.target)
        and (
            dependency.symbol.startswith("_")
            or any(part.startswith("_") for part in dependency.target.split(".")[3:])
        )
    }


def _is_private(part: str) -> bool:
    """`_name`, but neither `__name__` nor the `_name_` that enum reserves."""
    return part.startswith("_") and not part.endswith("_") and part[1:2] != "_"


def _breaks_privacy(dependency: Dependency, modules: Set[str]) -> bool:
    parts = [*dependency.target.split("."), *filter(None, [dependency.symbol])]
    defining = ""
    for depth, part in enumerate(parts, start=1):
        name = ".".join(parts[:depth])
        if name in modules:
            defining = name
            package = ".".join(parts[: depth - 1])
            if _is_private(part) and not _within(dependency.source, package):
                return True
        elif _is_private(part) and dependency.source != defining:
            return True
    return False


def outside_private_uses(
    dependencies: set[Dependency], modules: Set[str]
) -> set[Dependency]:
    """Private names used outside their module, or modules outside their package."""
    return {
        dependency
        for dependency in dependencies
        if dependency.target.split(".")[0] == "app"
        and _breaks_privacy(dependency, modules)
    }


def new_private_uses(before: set[Dependency], after: set[Dependency]) -> list[str]:
    """Uses the change adds, letting a use of the same name move between files."""
    removed = Counter(dependency.symbol for dependency in before - after)
    added = []
    for dependency in sorted(after - before):
        if removed[dependency.symbol]:
            removed[dependency.symbol] -= 1
        else:
            added.append(dependency.private_key)
    return added


def _git(root: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=root, capture_output=True, text=True, check=True
    ).stdout


def private_uses_at(
    root: Path, commit: str, only: set[str] | None = None
) -> set[Dependency]:
    """Read one commit; `only` limits which sources are parsed."""
    listing = _git(root, "ls-tree", "-r", "-z", "--name-only", commit, "--", "app")
    files = {name for name in listing.split("\0") if name.endswith(".py")}
    modules = {module_name(root / file, root) for file in files}
    dependencies: set[Dependency] = set()
    for file in sorted(files if only is None else files & only):
        name = module_name(root / file, root)
        source = _git(root, "show", f"{commit}:./{file}")
        dependencies |= imports(
            source, name, package=file.endswith("__init__.py"), filename=file
        )
    return outside_private_uses(dependencies, modules)


def check_private_uses(root: Path, base: str, head: str) -> list[str]:
    listing = _git(
        root, "diff", "--relative", "--no-renames", "--name-only", "-z", base, head
    )
    changed = set(listing.split("\0"))
    return new_private_uses(
        private_uses_at(root, base, changed), private_uses_at(root, head, changed)
    )


def implicit_api_exports(
    dependencies: set[Dependency], sources: dict[str, str]
) -> set[str]:
    """Imported dependencies are not operation APIs unless explicitly exported."""
    hidden: dict[str, set[str]] = {}
    for name, source in sources.items():
        if not name.startswith("app.modules."):
            continue
        imported: set[str] = set()
        exported: set[str] = set()
        for node in ast.parse(source).body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                imported.update(
                    alias.asname or alias.name.split(".")[0] for alias in node.names
                )
            if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "__all__"
                for target in node.targets
            ):
                exported.update(ast.literal_eval(node.value))
        hidden[name] = imported - exported

    result: set[str] = set()
    for dependency in dependencies:
        if not dependency.source.startswith("app.api."):
            continue
        reference = f"{dependency.target}.{dependency.symbol}".rstrip(".")
        parts = reference.split(".")
        for boundary in range(len(parts) - 1, 2, -1):
            module = ".".join(parts[:boundary])
            if module in hidden:
                member = parts[boundary]
                if member in hidden[module]:
                    result.add(f"{dependency.source} -> {module}.{member}")
                break
    return result


def inspect(root: Path) -> dict[str, list[str]]:
    paths = list((root / "app").rglob("*.py"))
    sources = {module_name(path, root): path.read_text() for path in paths}
    files = {
        module_name(path, root): path.relative_to(root).as_posix() for path in paths
    }
    modules = {module_name(path, root) for path in paths}
    dependencies = set().union(
        *(
            imports(
                path.read_text(),
                module_name(path, root),
                package=path.name == "__init__.py",
                filename=str(path),
            )
            for path in paths
        )
    )
    return {
        "cyclic_dependencies": sorted(cyclic_edges(graph_for(dependencies, modules))),
        "mutual_owner_dependencies": sorted(mutual_dependencies(dependencies, files)),
        "private_dependencies": sorted(
            violations(dependencies) | implicit_api_exports(dependencies, sources)
        ),
        "legacy_imports": sorted(
            {
                dependency.key
                for dependency in dependencies
                if dependency.target == "app.services"
                or dependency.target.startswith("app.services.")
            }
        ),
        "transport_dependencies": sorted(
            {
                dependency.key
                for dependency in dependencies
                if dependency.source.startswith(("app.modules.", "app.runtime."))
                and (
                    dependency.target.startswith(("app.api", "app.bootstrap"))
                    or dependency.target == "fastapi"
                    or dependency.target.startswith("fastapi.")
                    or dependency.target
                    in {
                        "starlette.requests",
                        "starlette.responses",
                        "starlette.exceptions",
                        "starlette.websockets",
                    }
                )
            }
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Check application boundaries.")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--base", help="reject private uses added since this commit")
    action.add_argument(
        "--list-private", action="store_true", help="list today's private uses"
    )
    parser.add_argument("--head", default="HEAD", help="commit to judge or list")
    arguments = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    try:
        if arguments.list_private:
            uses = sorted(
                item.private_key for item in private_uses_at(root, arguments.head)
            )
            print(*uses, f"{len(uses)} private uses from outside their owner", sep="\n")
            return
        if arguments.base:
            added = check_private_uses(root, arguments.base, arguments.head)
            for use in added:
                print(
                    f"{use}: private to its module, or to the package that holds a "
                    "private module. Give it a public name there, or move this use in."
                )
            sys.exit(bool(added))
    except subprocess.CalledProcessError as error:
        parser.error(
            f"{error.stderr.strip()}\nFetch the commit to compare with: "
            "`git fetch origin main` locally, `fetch-depth: 2` in a CI checkout."
        )
    current = inspect(root)
    baseline = json.loads((root / "architecture-debt.json").read_text())
    if any(baseline.values()):
        raise SystemExit(
            "Architecture debt is resolved; new exceptions are prohibited."
        )
    errors = {
        kind: {
            "new": sorted(set(values) - set(baseline.get(kind, []))),
            "resolved": sorted(set(baseline.get(kind, [])) - set(values)),
        }
        for kind, values in current.items()
        if set(values) != set(baseline.get(kind, []))
    }
    if errors:
        raise SystemExit(json.dumps(errors, indent=2))
    print(
        "Architecture contracts hold; recorded debt:",
        {key: len(value) for key, value in current.items()},
    )


if __name__ == "__main__":
    main()
