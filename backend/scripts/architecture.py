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

The base commit also records every mutual owner pair. New pairs fail even when
neither owner has a named contract. Attribute access through values is not seen.
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Set
from dataclasses import dataclass
from importlib.util import resolve_name
from io import BytesIO
from pathlib import Path

# Owners that must never depend back on an owner within the listed scopes once
# that owner depends on them. Every relation named here is one-way today, so the
# contract needs no exceptions. Other mutual owners stay outside the contract
# until their dependency direction is resolved.
ONE_WAY_OWNERS: Mapping[str, tuple[str, ...]] = {
    "app.db": ("app.modules", "app.schemas"),
    "app.modules.analytics": ("app.modules.administration", "app.modules.library"),
    "app.modules.derivatives": ("app.modules.library",),
    "app.modules.identity": ("app.modules",),
    "app.modules.inference": ("app.modules.search",),
    "app.modules.library": ("app.modules.administration",),
    "app.modules.media": ("app.modules.derivatives",),
    "app.modules.notifications": ("app.modules.administration",),
    "app.modules.printing": ("app.modules.library",),
    "app.modules.sources": ("app.modules.administration",),
    "app.modules.storage": (
        "app.modules.library",
        "app.modules.backups",
        "app.modules.ingestion",
    ),
    "app.modules.work": (
        "app.modules.administration",
        "app.modules.derivatives",
        "app.modules.ingestion",
    ),
    "app.core": (
        "app.api",
        "app.modules.ingestion",
        "app.modules.library",
        "app.modules.storage",
    ),
    "app.runtime": ("app.modules.storage",),
    "app.schemas": ("app.modules.inference",),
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


def _literal_module(call: ast.Call) -> str | None:
    def argument(position: int, keyword: str) -> str | None:
        value = (
            call.args[position]
            if len(call.args) > position
            else next((kw.value for kw in call.keywords if kw.arg == keyword), None)
        )
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return value.value
        return None

    module = argument(0, "name")
    if not module or not module.startswith("."):
        return module
    package = argument(1, "package")
    if not package:
        return None
    try:
        return resolve_name(module, package)
    except ImportError:
        return None


def imports(
    source: str, name: str, *, package: bool = False, filename: str = "<unknown>"
) -> set[Dependency]:
    result: set[Dependency] = set()

    type Bindings = frozenset[tuple[str, bool]]
    type Aliases = dict[str, Bindings]

    def merge_bindings(taken: Bindings, other: Bindings, type_only: bool) -> Bindings:
        if type_only:
            taken = frozenset((module, False) for module, _ in taken - other)
        return taken | other

    def fixed_elements(node: ast.expr) -> list[ast.expr] | None:
        if isinstance(node, (ast.Tuple, ast.List)) and not any(
            isinstance(item, ast.Starred) for item in node.elts
        ):
            return node.elts
        return None

    def irrefutable(pattern: ast.pattern) -> bool:
        if isinstance(pattern, ast.MatchAs):
            return pattern.pattern is None or irrefutable(pattern.pattern)
        return isinstance(pattern, ast.MatchOr) and any(
            map(irrefutable, pattern.patterns)
        )

    class Closure:
        """Analyze a body once with the bindings from all its possible uses."""

        def __init__(self, visit: Callable[[Aliases], None]) -> None:
            self.visit = visit
            self.captured: Aliases | None = None

        def observe(self, aliases: Aliases) -> None:
            if self.captured is None:
                self.captured = aliases.copy()
                return
            for key, bindings in aliases.items():
                self.captured[key] = self.captured.get(key, frozenset()) | bindings

        def resolve(self, final: Aliases) -> None:
            self.visit(final if self.captured is None else self.captured)

    class Visitor(ast.NodeVisitor):
        runtime = True
        annotation = False

        def __init__(self) -> None:
            self.aliases: Aliases = {}
            self.closures: dict[str, Closure] = {}
            self.bodies: list[Closure] = []
            self.conditional_values: dict[ast.IfExp | ast.BoolOp, Bindings] = {}
            self.class_parent: Aliases | None = None
            self.breaks: list[list[Aliases]] = []
            self.depth = 0

        def visit_annotation(self, node: ast.AST) -> None:
            previous = self.annotation
            self.annotation = True
            self.visit_type(node)
            self.annotation = previous

        def visit_type(self, node: ast.AST) -> None:
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                try:
                    expression = ast.parse(node.value.strip(), filename, mode="eval")
                except SyntaxError, ValueError, RecursionError:
                    return
                quoted = Visitor()
                quoted.aliases = self.aliases.copy()
                quoted.depth = self.depth
                quoted.runtime = False
                quoted.visit_annotation(expression.body)
                return
            if isinstance(node, ast.Subscript):
                self.visit(node.value)
                args = (
                    node.slice.elts
                    if isinstance(node.slice, ast.Tuple)
                    else [node.slice]
                )
                kind = self.annotation_kind(node.value)
                for index, item in enumerate(args):
                    if kind == "Literal" or (kind == "Annotated" and index > 0):
                        self.visit(item)
                    else:
                        self.visit_type(item)
            elif isinstance(node, ast.List):
                for item in node.elts:
                    self.visit_type(item)
            elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
                self.visit_type(node.left)
                self.visit_type(node.right)
            else:
                self.visit(node)

        def annotation_kind(self, value: ast.expr) -> str | None:
            if isinstance(value, ast.Attribute):
                return value.attr
            if isinstance(value, ast.Name):
                for module, _ in self.module_bindings(value):
                    owner, _, kind = module.rpartition(".")
                    if owner in ("typing", "typing_extensions"):
                        return kind
                return value.id
            return None

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            self.visit_annotation(node.annotation)
            if node.value is not None:
                self.visit_Assign(ast.Assign(targets=[node.target], value=node.value))
            else:
                self.visit(node.target)

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            previous = self.aliases
            parent = self.class_parent
            if parent is None:
                self.class_parent = previous
            self.aliases = previous.copy()
            self.generic_visit(node)
            self.aliases = previous
            self.aliases.pop(node.name, None)
            self.class_parent = parent

        def visit_Name(self, node: ast.Name) -> None:
            if isinstance(node.ctx, ast.Load) and (body := self.closures.get(node.id)):
                body.observe(self.aliases)

        def visit_FunctionDef(
            self,
            node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda,
            binding: str | None = None,
        ) -> None:
            args = node.args
            positional = [*args.posonlyargs, *args.args]
            first_default = len(positional) - len(args.defaults)
            defaults: Aliases = {}
            for parameter, default in zip(
                [*positional[first_default:], *args.kwonlyargs],
                [*args.defaults, *args.kw_defaults],
                strict=True,
            ):
                if default is not None:
                    self.visit(default)
                    if bindings := self.module_bindings(default):
                        defaults[parameter.arg] = bindings
            if not isinstance(node, ast.Lambda):
                for decorator in node.decorator_list:
                    self.visit(decorator)

            self.depth += 1
            parameters = [
                arg
                for arg in ast.iter_child_nodes(node.args)
                if isinstance(arg, ast.arg)
            ]
            for parameter in parameters:
                if parameter.annotation is not None:
                    self.visit_annotation(parameter.annotation)
            if not isinstance(node, ast.Lambda):
                for type_param in node.type_params:
                    self.visit_annotation(type_param)
                if node.returns:
                    self.visit_annotation(node.returns)
                self.aliases.pop(node.name, None)
                binding = node.name

            child = Visitor()
            child.depth = self.depth
            child.runtime = self.runtime
            child.annotation = self.annotation
            self.depth -= 1

            def visit_body(captured: Aliases) -> None:
                child.aliases = captured.copy()
                for parameter in parameters:
                    child.aliases.pop(parameter.arg, None)
                child.aliases.update(defaults)
                if isinstance(node, ast.Lambda):
                    child.visit(node.body)
                else:
                    for statement in node.body:
                        child.visit(statement)
                for body in child.bodies:
                    body.resolve(child.aliases)

            # Collect uses across branches before resolving a named closure.
            # Defaults above still see the bindings at definition time.
            if binding is not None and self.depth and self.class_parent is None:
                closure = Closure(visit_body)
                self.closures[binding] = closure
                self.bodies.append(closure)
            else:
                visit_body(
                    self.aliases if self.class_parent is None else self.class_parent
                )

        visit_AsyncFunctionDef = visit_FunctionDef
        visit_Lambda = visit_FunctionDef

        def module_bindings(self, value: ast.expr) -> Bindings:
            if isinstance(value, (ast.IfExp, ast.BoolOp)):
                return self.conditional_values[value]
            if isinstance(value, ast.NamedExpr):
                return self.module_bindings(value.value)
            if isinstance(value, ast.Name):
                return self.aliases.get(value.id, frozenset())
            if isinstance(value, ast.Attribute):
                parts = []
                while isinstance(value, ast.Attribute):
                    parts.append(value.attr)
                    value = value.value
                suffix = "." + ".".join(reversed(parts))
                return frozenset(
                    (root + suffix, runtime and dep.runtime)
                    for root, runtime in self.module_bindings(value)
                    for dep in result
                    if not dep.symbol and dep.target == root + suffix
                )
            if not isinstance(value, ast.Call):
                return frozenset()
            match value.func:
                case ast.Name(id=local):
                    expected = "importlib.import_module"
                case ast.Attribute(value=ast.Name(id=local), attr="import_module"):
                    expected = "importlib"
                case _:
                    return frozenset()
            bindings = self.aliases.get(local)
            if not bindings or not (module := _literal_module(value)):
                return frozenset()
            return frozenset(
                (module, self.runtime and runtime)
                for target, runtime in bindings
                if target == expected
                and (runtime or not self.runtime or self.annotation)
            )

        def visit_Call(self, node: ast.Call) -> None:
            for module, runtime in self.module_bindings(node):
                result.add(Dependency(name, module, "", runtime, self.depth > 0))
            self.generic_visit(node)

        def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
            self.visit(node.value)
            self.bind_target(node.target, self.module_bindings(node.value))

        def visit_Assign(self, node: ast.Assign) -> None:
            elements = fixed_elements(node.value)
            items = []
            if (
                isinstance(node.value, ast.Name)
                and (closure := self.closures.get(node.value.id))
                and all(isinstance(target, ast.Name) for target in node.targets)
            ):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self.closures[target.id] = closure
                        self.aliases.pop(target.id, None)
                return
            if (
                isinstance(node.value, ast.Lambda)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                self.visit_FunctionDef(node.value, node.targets[0].id)
            elif elements is None:
                self.visit(node.value)
            else:
                for element in elements:
                    self.visit(element)
                    items.append(self.module_bindings(element))

            modules = self.module_bindings(node.value)
            for target in node.targets:
                destinations = fixed_elements(target)
                if destinations is not None and len(destinations) == len(items):
                    for destination, bindings in zip(destinations, items, strict=True):
                        self.bind_target(destination, bindings)
                else:
                    self.bind_target(target, modules)

        def visit_BoolOp(self, node: ast.BoolOp) -> None:
            exits = []
            modules: set[tuple[str, bool]] = set()
            for value in node.values:
                self.visit(value)
                modules.update(self.module_bindings(value))
                if value is not node.values[-1]:
                    exits.append(self.aliases.copy())
            self.conditional_values[node] = frozenset(modules)
            for bindings in exits:
                self.merge_aliases(bindings)

        def visit_branch(self, branch: list[ast.stmt] | ast.expr) -> Bindings:
            if isinstance(branch, ast.expr):
                self.visit(branch)
                return self.module_bindings(branch)
            for child in branch:
                self.visit(child)
            return frozenset()

        def visit_If(self, node: ast.If | ast.IfExp) -> None:
            self.visit(node.test)
            outer = self.aliases
            self.aliases = outer.copy()
            previous = self.runtime
            type_only = ast.unparse(node.test) in {
                "TYPE_CHECKING",
                "typing.TYPE_CHECKING",
            }
            self.runtime = previous and not type_only
            body = self.visit_branch(node.body)
            taken = self.aliases
            self.runtime = previous
            self.aliases = outer
            other = self.visit_branch(node.orelse)
            if isinstance(node, ast.IfExp):
                self.conditional_values[node] = merge_bindings(body, other, type_only)
            self.merge_aliases(taken, type_only=type_only)

        visit_IfExp = visit_If

        def merge_aliases(self, taken: Aliases, *, type_only: bool = False) -> None:
            if taken == self.aliases:
                return
            for key, bindings in taken.items():
                self.aliases[key] = merge_bindings(
                    bindings, self.aliases.get(key, frozenset()), type_only
                )

        def visit_Match(self, node: ast.Match) -> None:
            self.visit(node.subject)
            remaining = self.aliases
            subject = (
                remaining.get(node.subject.id)
                if isinstance(node.subject, ast.Name)
                else None
            )
            exits = []
            for case in node.cases:
                self.aliases = remaining.copy()
                self.visit(case.pattern)
                for capture in ast.walk(case.pattern):
                    if (
                        isinstance(capture, (ast.MatchAs, ast.MatchStar))
                        and capture.name
                    ):
                        self.aliases.pop(capture.name, None)
                    if isinstance(capture, ast.MatchMapping) and capture.rest:
                        self.aliases.pop(capture.rest, None)
                if (
                    subject
                    and isinstance(case.pattern, ast.MatchAs)
                    and case.pattern.name
                ):
                    self.aliases[case.pattern.name] = subject
                if case.guard is not None:
                    self.visit(case.guard)
                if irrefutable(case.pattern):
                    remaining = self.aliases.copy() if case.guard is not None else {}
                for child in case.body:
                    self.visit(child)
                exits.append(self.aliases)
            self.aliases = remaining
            for bindings in exits:
                self.merge_aliases(bindings)

        def literal_modules(self, iterable: ast.expr) -> frozenset[tuple[str, bool]]:
            if not isinstance(iterable, (ast.List, ast.Tuple, ast.Set)):
                return frozenset()
            return frozenset(
                binding
                for item in iterable.elts
                if isinstance(item, ast.Name)
                for binding in self.aliases.get(item.id, ())
            )

        def bind_target(
            self, target: ast.expr, values: frozenset[tuple[str, bool]]
        ) -> None:
            self.visit(target)
            for binding in ast.walk(target):
                if isinstance(binding, ast.Name) and isinstance(binding.ctx, ast.Store):
                    self.aliases.pop(binding.id, None)
            if values and isinstance(target, ast.Name):
                self.aliases[target.id] = values

        def visit_ListComp(
            self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp
        ) -> None:
            first = node.generators[0]
            self.visit(first.iter)
            values = self.literal_modules(first.iter)
            previous = self.aliases
            parent = self.class_parent
            self.aliases = (previous if parent is None else parent).copy()
            self.class_parent = None
            for generator in node.generators:
                if generator is not first:
                    self.visit(generator.iter)
                    values = self.literal_modules(generator.iter)
                self.bind_target(generator.target, values)
                for condition in generator.ifs:
                    self.visit(condition)
            if isinstance(node, ast.DictComp):
                self.visit(node.key)
                self.visit(node.value)
            else:
                self.visit(node.elt)
            self.class_parent = parent
            self.aliases = previous

        visit_SetComp = visit_ListComp
        visit_DictComp = visit_ListComp
        visit_GeneratorExp = visit_ListComp

        def visit_With(self, node: ast.With | ast.AsyncWith) -> None:
            suppressed_entry_failures = []
            for index, item in enumerate(node.items):
                if index:
                    suppressed_entry_failures.append(self.aliases.copy())
                self.visit(item.context_expr)
                if item.optional_vars is not None:
                    self.bind_target(item.optional_vars, frozenset())
            for child in node.body:
                self.visit(child)
            for bindings in suppressed_entry_failures:
                self.merge_aliases(bindings)

        visit_AsyncWith = visit_With

        def visit_For(self, node: ast.For | ast.AsyncFor | ast.While) -> None:
            self.visit(node.test if isinstance(node, ast.While) else node.iter)
            before = self.aliases.copy()
            if not isinstance(node, ast.While):
                self.bind_target(node.target, self.literal_modules(node.iter))
            self.breaks.append([])
            for child in node.body:
                self.visit(child)
            exits = self.breaks.pop()
            self.merge_aliases(before)
            for child in node.orelse:
                self.visit(child)
            for bindings in exits:
                self.merge_aliases(bindings)

        def visit_Break(self, node: ast.Break) -> None:
            if self.breaks:
                self.breaks[-1].append(self.aliases.copy())

        visit_AsyncFor = visit_For
        visit_While = visit_For

        def visit_Try(self, node: ast.Try | ast.TryStar) -> None:
            interrupted = self.aliases.copy()
            for child in node.body:
                self.visit(child)
                for key, bindings in self.aliases.items():
                    interrupted[key] = interrupted.get(key, frozenset()) | bindings
            for child in node.orelse:
                self.visit(child)
            for handler in node.handlers:
                completed = self.aliases
                self.aliases = interrupted.copy()
                if handler.type is not None:
                    self.visit(handler.type)
                if handler.name is not None:
                    self.aliases.pop(handler.name, None)
                for child in handler.body:
                    self.visit(child)
                self.merge_aliases(completed)
            for child in node.finalbody:
                self.visit(child)

        visit_TryStar = visit_Try

        def visit_Import(self, node: ast.Import) -> None:
            for alias in node.names:
                result.add(
                    Dependency(name, alias.name, "", self.runtime, self.depth > 0)
                )
                root = alias.name.split(".")[0]
                target = alias.name if alias.asname else root
                self.aliases[alias.asname or root] = frozenset({(target, self.runtime)})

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
                self.aliases[alias.asname or alias.name] = frozenset(
                    {(f"{target}.{alias.name}", self.runtime)}
                )

        def visit_Attribute(self, node: ast.Attribute) -> None:
            self.generic_visit(node)
            parts = []
            value = node
            while isinstance(value, ast.Attribute):
                parts.append(value.attr)
                value = value.value
            for module, runtime in self.module_bindings(value):
                if self.runtime and not runtime and not self.annotation:
                    continue
                private = node.attr.startswith("_") and not node.attr.startswith("__")
                if private or (
                    name.startswith("app.api.") and module.startswith("app.")
                ):
                    target = ".".join([module, *reversed(parts[1:])])
                    result.add(
                        Dependency(
                            name,
                            target,
                            node.attr,
                            self.runtime and runtime,
                            self.depth > 0,
                        )
                    )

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


def _owner_edges(
    dependencies: set[Dependency],
) -> dict[tuple[str, str], list[Dependency]]:
    edges: dict[tuple[str, str], list[Dependency]] = defaultdict(list)
    for dependency in dependencies:
        target = _owner_reference(dependency)
        source = owner(dependency.source)
        if target.startswith("app.") and target != source:
            edges[source, target].append(dependency)
    return edges


def mutual_dependencies(
    dependencies: set[Dependency],
    files: Mapping[str, str],
    contracts: Mapping[str, tuple[str, ...]] = ONE_WAY_OWNERS,
) -> set[str]:
    """Report each edge that makes a one-way owner depend on its dependent.

    The reverse edge shown is the strongest existing evidence: runtime before
    deferred before type-only.
    """
    edges = _owner_edges(dependencies)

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
    """A consumer may move without granting access to a different declaration."""
    removed = Counter((d.target, d.symbol) for d in before - after)
    added = []
    for dependency in sorted(after - before):
        declaration = dependency.target, dependency.symbol
        if removed[declaration]:
            removed[declaration] -= 1
        else:
            added.append(dependency.private_key)
    return added


def _git(root: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=root, capture_output=True, text=True, check=True
    ).stdout


@dataclass(frozen=True)
class Boundaries:
    private: set[Dependency]
    pairs: dict[tuple[str, str], str]


def boundaries_at(root: Path, commit: str) -> Boundaries:
    """Read committed Python blobs in one batch, without checking out either tree."""
    listing = _git(root, "ls-tree", "-r", "-z", commit, "--", "app")
    blobs = {}
    for entry in listing.split("\0"):
        if entry.endswith(".py"):
            metadata, path = entry.split("\t", 1)
            blobs[path] = metadata.split()[2]
    batch = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=root,
        input="".join(f"{oid}\n" for oid in blobs.values()).encode(),
        capture_output=True,
        check=True,
    )
    stream = BytesIO(batch.stdout)
    files = {}
    dependencies: set[Dependency] = set()
    for path, oid in blobs.items():
        header = stream.readline().split()
        if header[:2] != [oid.encode(), b"blob"]:
            raise ValueError(f"Cannot read {commit}:app source {path}")
        source = stream.read(int(header[2])).decode()
        if stream.read(1) != b"\n":
            raise ValueError(f"Incomplete source for {path}")
        name = module_name(root / path, root)
        files[name] = path
        dependencies |= imports(
            source, name, package=path.endswith("__init__.py"), filename=path
        )

    edges = _owner_edges(dependencies)
    pairs = {
        (a, b): f"{files[min(edges[a, b]).source]} and {files[min(edges[b, a]).source]}"
        for a, b in edges
        if a < b and (b, a) in edges
    }
    return Boundaries(outside_private_uses(dependencies, files.keys()), pairs)


def check_boundaries(root: Path, base: str, head: str) -> tuple[list[str], list[str]]:
    before = boundaries_at(root, base)
    after = boundaries_at(root, head)
    added = sorted(after.pairs.keys() - before.pairs.keys())
    return new_private_uses(before.private, after.private), [
        f"{a} <-> {b}: {after.pairs[a, b]}. Keep the dependency one-way."
        for a, b in added
    ]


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


def _transport_dependencies(dependencies: set[Dependency]) -> set[str]:
    result: set[str] = set()
    for dependency in dependencies:
        if not dependency.source.startswith(("app.modules.", "app.runtime.")):
            continue
        target = dependency.target
        if target in {"app", "starlette"} and dependency.symbol:
            target = f"{target}.{dependency.symbol}"
        if (
            _within(target, "app.api")
            or _within(target, "app.bootstrap")
            or _within(target, "fastapi")
            or target
            in {
                "starlette.requests",
                "starlette.responses",
                "starlette.exceptions",
                "starlette.websockets",
            }
        ):
            result.add(f"{dependency.source} -> {target}")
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
        "transport_dependencies": sorted(_transport_dependencies(dependencies)),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Check application boundaries.")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--base", help="reject new private uses and mutual owner pairs")
    action.add_argument(
        "--list-private", action="store_true", help="list today's private uses"
    )
    parser.add_argument("--head", default="HEAD", help="commit to judge or list")
    arguments = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    try:
        if arguments.list_private:
            uses = sorted(
                item.private_key for item in boundaries_at(root, arguments.head).private
            )
            print(*uses, f"{len(uses)} private uses from outside their owner", sep="\n")
            return
        if arguments.base:
            added, pairs = check_boundaries(root, arguments.base, arguments.head)
            for use in added:
                print(
                    f"{use}: private to its module, or to the package that holds a "
                    "private module. Give it a public name there, or move this use in."
                )
            for pair in pairs:
                print(pair)
            sys.exit(bool(added or pairs))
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
