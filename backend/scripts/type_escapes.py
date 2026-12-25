"""How often a module steps outside the type checker.

``Any`` and an ignore comment have the same effect: whatever follows is accepted
unread. ``Any`` is counted by the name it is bound to in the syntax tree, so an
import under another name or through one of our modules, ``typing.Any`` and a quoted
annotation count like any other use. The import itself does not, and neither does
another library's ``Any``. A comment that lowers Pyright for a whole file and
``no_type_check`` count as ignore comments. This catches accidents, not evasion.
"""

import ast
import io
import re
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass

TYPING = ("typing", "typing_extensions")
OURS = ("app", "printstash_core")
IGNORE = re.compile(
    r"\b(?:type|pyright|ty):\s*ignore\b"
    r"|\bpyright:(?:[^,#]*,)*\s*(?:basic\b|standard\b"
    r"|report\w+\s*=\s*(?:false|none|warning|information)\b)"
)


@dataclass(frozen=True)
class Escapes:
    any: int = 0
    ignores: int = 0


def _last_name(node: ast.expr) -> str | None:
    match node:
        case ast.Name(id=name) | ast.Attribute(attr=name):
            return name
    return None


class _CastTargets(ast.NodeVisitor):
    """Resolve cast calls in their own lexical scope, including local imports."""

    def __init__(self) -> None:
        self.bindings: dict[str, str] = {}
        self.targets: list[ast.expr] = []

    def visit_Import(self, node: ast.Import) -> None:
        for item in node.names:
            name = item.asname or item.name.partition(".")[0]
            self.bindings[name] = item.name if item.asname else name

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for item in node.names:
            self.bindings[item.asname or item.name] = f"{node.module}.{item.name}"

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.bindings.pop(node.id, None)

    def visit_FunctionDef(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda
    ) -> None:
        if not isinstance(node, ast.Lambda):
            for decorator in node.decorator_list:
                self.visit(decorator)
        self.visit(node.args)
        if not isinstance(node, ast.Lambda):
            self.bindings.pop(node.name, None)
        outer = self.bindings
        self.bindings = outer.copy()
        for arg in ast.iter_child_nodes(node.args):
            if isinstance(arg, ast.arg):
                self.bindings.pop(arg.arg, None)
        if isinstance(node, ast.Lambda):
            self.visit(node.body)
        else:
            for statement in node.body:
                self.visit(statement)
        self.bindings = outer

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_Lambda = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        outer = self.bindings
        self.bindings = outer.copy()
        self.generic_visit(node)
        self.bindings = outer
        self.bindings.pop(node.name, None)

    def visit_Assign(self, node: ast.Assign | ast.AnnAssign) -> None:
        if isinstance(node, ast.AnnAssign):
            self.visit(node.annotation)
            if node.value is None:
                return
            targets = [node.target]
        else:
            targets = node.targets
        self.visit(node.value)
        binding = self._cast_name(node.value)
        for target in targets:
            self.visit(target)
            if binding is not None and isinstance(target, ast.Name):
                self.bindings[target.id] = binding

    visit_AnnAssign = visit_Assign

    def visit_ListComp(
        self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp
    ) -> None:
        self.visit(node.generators[0].iter)
        outer = self.bindings
        self.bindings = outer.copy()
        for index, generator in enumerate(node.generators):
            if index:
                self.visit(generator.iter)
            self.visit(generator.target)
            for condition in generator.ifs:
                self.visit(condition)
        if isinstance(node, ast.DictComp):
            self.visit(node.key)
            self.visit(node.value)
        else:
            self.visit(node.elt)
        self.bindings = outer

    visit_SetComp = visit_ListComp
    visit_DictComp = visit_ListComp
    visit_GeneratorExp = visit_ListComp

    def _cast_name(self, func: ast.expr) -> str | None:
        parts = []
        while isinstance(func, ast.Attribute):
            parts.append(func.attr)
            func = func.value
        if isinstance(func, ast.Name) and func.id in self.bindings:
            name = ".".join([self.bindings[func.id], *reversed(parts)])
            module, _, method = name.rpartition(".")
            if method == "cast" and (
                module in TYPING or module.partition(".")[0] in OURS
            ):
                return name
        return None

    def visit_Call(self, node: ast.Call) -> None:
        if self._cast_name(node.func) is not None:
            if node.args:
                self.targets.append(node.args[0])
            else:
                self.targets.extend(k.value for k in node.keywords if k.arg == "typ")
        self.generic_visit(node)


def _type_expressions(tree: ast.AST) -> Iterator[ast.expr]:
    """Every expression that a checker reads as a type, where a string is code."""
    for node in ast.walk(tree):
        match node:
            case ast.arg(annotation=ast.expr() as annotation):
                yield annotation
            case (
                ast.FunctionDef(returns=ast.expr() as returns)
                | ast.AsyncFunctionDef(returns=ast.expr() as returns)
            ):
                yield returns
            case ast.AnnAssign(annotation=annotation, value=value):
                yield annotation
                if value is not None and _last_name(annotation) == "TypeAlias":
                    yield value
            case ast.TypeAlias(value=value):
                yield value
            case ast.TypeVar(bound=ast.expr() as bound):
                yield bound
            case ast.ClassDef(bases=bases):
                yield from bases
    calls = _CastTargets()
    calls.visit(tree)
    yield from calls.targets


def _quoted(node: ast.AST) -> Iterator[ast.expr]:
    """The expressions written as strings inside a type expression."""
    match node:
        case ast.Constant(value=str(text)):
            try:
                expression = ast.parse(f"({text})", mode="eval").body
            except SyntaxError:
                return
            yield expression
            yield from _quoted(expression)
        case ast.Subscript(value=value) if _last_name(value) == "Literal":
            return
        case ast.Subscript(value=value, slice=ast.Tuple(elts=[annotated, *_])) if (
            _last_name(value) == "Annotated"
        ):
            yield from _quoted(annotated)
        case _:
            for child in ast.iter_child_nodes(node):
                yield from _quoted(child)


def _count_any(tree: ast.Module) -> int:
    names: set[str] = set()
    modules: set[str] = set()
    for node in ast.walk(tree):
        match node:
            case ast.ImportFrom(module=str(module), names=aliases) if (
                module in TYPING or module.partition(".")[0] in OURS
            ):
                names |= {
                    item.asname or item.name for item in aliases if item.name == "Any"
                }
            case ast.Import(names=aliases):
                modules |= {
                    item.asname or item.name for item in aliases if item.name in TYPING
                }

    def used(root: ast.AST) -> int:
        count = 0
        for node in ast.walk(root):
            match node:
                case ast.Name(id=name):
                    count += name in names
                case ast.Attribute(value=ast.Name(id=module), attr="Any"):
                    count += module in modules
        return count

    if not names and not modules:
        return 0
    return used(tree) + sum(
        used(quoted)
        for expression in _type_expressions(tree)
        for quoted in _quoted(expression)
    )


def _count_ignores(source: str, tree: ast.Module) -> int:
    aliases = {
        item.asname
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.level == 0
        and node.module in TYPING
        for item in node.names
        if item.name == "no_type_check" and item.asname
    }
    unchecked = sum(
        _last_name(node) == "no_type_check"
        or (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id in aliases
        )
        for node in ast.walk(tree)
        if isinstance(node, ast.expr)
    )
    return unchecked + sum(
        len(IGNORE.findall(token.string))
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT
    )


def escapes(source: str) -> Escapes:
    tree = ast.parse(source)
    return Escapes(any=_count_any(tree), ignores=_count_ignores(source, tree))
