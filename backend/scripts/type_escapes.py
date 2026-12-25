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
from contextlib import contextmanager
from dataclasses import dataclass

TYPING = ("typing", "typing_extensions")
TYPED_DICTS = frozenset((module, "TypedDict") for module in TYPING)
GENERIC_BUILTINS = ("dict", "frozenset", "list", "set", "tuple", "type")
GENERIC_ABCS = frozenset(
    "AsyncGenerator AsyncIterable AsyncIterator Awaitable Callable Collection "
    "Container Coroutine Generator ItemsView Iterable Iterator KeysView Mapping "
    "MappingView MutableMapping MutableSequence MutableSet Reversible Sequence "
    "Set ValuesView".split()
)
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


class _AnyUses(ast.NodeVisitor):
    """Resolve typing names where they are used, parsing strings only in types."""

    def __init__(self) -> None:
        self.bindings = {name: f"builtins.{name}" for name in GENERIC_BUILTINS}
        self.enclosing = self.bindings
        self.count = 0
        self.in_type = False

    @contextmanager
    def _scope(self, *, class_body: bool = False) -> Iterator[None]:
        """Class names are visible in signatures but do not form a closure."""
        outer, enclosing = self.bindings, self.enclosing
        self.bindings = enclosing.copy()
        if not class_body:
            self.enclosing = self.bindings
        try:
            yield
        finally:
            self.bindings, self.enclosing = outer, enclosing

    def _visit_expression(self, node: ast.expr, *, is_type: bool = True) -> None:
        previous = self.in_type
        self.in_type = is_type
        self.visit(node)
        self.in_type = previous

    def visit_Module(self, node: ast.Module) -> None:
        """Forward references can resolve imports below their declarations."""
        for statement in node.body:
            if isinstance(statement, (ast.Import, ast.ImportFrom)):
                self.visit(statement)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if self.in_type and isinstance(node.value, str):
            try:
                expression = ast.parse(f"({node.value})", mode="eval").body
            except SyntaxError:
                return
            self.visit(expression)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        marker = self._typing_name(node.value)
        if self.in_type and marker == "Literal":
            self._visit_expression(node.slice, is_type=False)
            return
        if self.in_type and marker == "Annotated" and isinstance(node.slice, ast.Tuple):
            for index, value in enumerate(node.slice.elts):
                self._visit_expression(value, is_type=index == 0)
            return
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        for item in node.names:
            name = item.asname or item.name.partition(".")[0]
            self.bindings[name] = item.name if item.asname else name

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        prefix = "." * node.level
        if node.module:
            prefix += f"{node.module}."
        for item in node.names:
            self.bindings[item.asname or item.name] = prefix + item.name

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.bindings.pop(node.id, None)
        elif self._typing_name(node) == "Any":
            self.count += 1

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.ctx, ast.Load) and self._typing_name(node) == "Any":
            self.count += 1
        self.generic_visit(node)

    def visit_arg(self, node: ast.arg) -> None:
        if node.annotation:
            self._visit_expression(node.annotation)

    def visit_TypeVar(self, node: ast.TypeVar) -> None:
        if node.bound:
            self._visit_expression(node.bound)
        if node.default_value:
            self._visit_expression(node.default_value)

    def visit_TypeAlias(self, node: ast.TypeAlias) -> None:
        for param in node.type_params:
            self.visit(param)
        self._visit_expression(node.value)
        self.visit(node.name)

    def visit_FunctionDef(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda
    ) -> None:
        if not isinstance(node, ast.Lambda):
            for decorator in node.decorator_list:
                self.visit(decorator)
        self.visit(node.args)
        if not isinstance(node, ast.Lambda):
            if node.returns:
                self._visit_expression(node.returns)
            for param in node.type_params:
                self.visit(param)
            self.bindings.pop(node.name, None)
        with self._scope():
            for arg in ast.iter_child_nodes(node.args):
                if isinstance(arg, ast.arg):
                    self.bindings.pop(arg.arg, None)
            if isinstance(node, ast.Lambda):
                self.visit(node.body)
            else:
                for statement in node.body:
                    self.visit(statement)

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_Lambda = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for expr in [*node.decorator_list, *node.type_params, *node.keywords]:
            self.visit(expr)
        for base in node.bases:
            self._visit_expression(base)
        with self._scope(class_body=True):
            for statement in node.body:
                self.visit(statement)
        self.bindings.pop(node.name, None)

    def visit_Assign(self, node: ast.Assign | ast.AnnAssign) -> None:
        if isinstance(node, ast.AnnAssign):
            self._visit_expression(node.annotation)
            value = node.value
            if value is None:
                return
            targets = [node.target]
            self._visit_expression(
                value, is_type=self._typing_name(node.annotation) == "TypeAlias"
            )
        else:
            targets = node.targets
            value = node.value
            self._visit_assignment_value(value)
        binding = self._typing_name(value)
        for target in targets:
            self.visit(target)
            if binding == "cast" and isinstance(target, ast.Name):
                self.bindings[target.id] = "typing.cast"

    visit_AnnAssign = visit_Assign

    def _visit_assignment_value(self, value: ast.expr) -> None:
        if isinstance(value, ast.BinOp) and isinstance(value.op, ast.BitOr):
            self._visit_assignment_value(value.left)
            self._visit_assignment_value(value.right)
            return
        generic = isinstance(value, ast.Subscript) and self._is_generic(value.value)
        self._visit_expression(value, is_type=generic)

    def visit_ListComp(
        self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp
    ) -> None:
        self.visit(node.generators[0].iter)
        with self._scope():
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

    visit_SetComp = visit_ListComp
    visit_DictComp = visit_ListComp
    visit_GeneratorExp = visit_ListComp

    def _qualified_name(self, func: ast.expr) -> tuple[str, str] | None:
        parts = []
        while isinstance(func, ast.Attribute):
            parts.append(func.attr)
            func = func.value
        if isinstance(func, ast.Name) and func.id in self.bindings:
            name = ".".join([self.bindings[func.id], *reversed(parts)])
            module, _, member = name.rpartition(".")
            return module, member
        return None

    def _is_generic(self, node: ast.expr) -> bool:
        if qualified := self._qualified_name(node):
            module, member = qualified
            return (
                (module in TYPING and not member.startswith("_"))
                or (module == "builtins" and member in GENERIC_BUILTINS)
                or (module == "collections.abc" and member in GENERIC_ABCS)
            )
        return False

    def _typing_name(self, func: ast.expr) -> str | None:
        if qualified := self._qualified_name(func):
            module, member = qualified
            if module in TYPING or module.partition(".")[0] in OURS:
                return member
        return None

    def visit_Call(self, node: ast.Call) -> None:
        is_cast = self._typing_name(node.func) == "cast"
        self._visit_expression(node.func, is_type=False)
        for index, arg in enumerate(node.args):
            if (
                index == 1
                and isinstance(arg, ast.Dict)
                and self._qualified_name(node.func) in TYPED_DICTS
            ):
                for key, value in zip(arg.keys, arg.values, strict=True):
                    if key is not None:
                        self._visit_expression(key, is_type=False)
                    self._visit_expression(value, is_type=key is not None)
            else:
                self._visit_expression(arg, is_type=is_cast and index == 0)
        for keyword in node.keywords:
            self._visit_expression(
                keyword.value,
                is_type=is_cast and not node.args and keyword.arg == "typ",
            )


def _count_any(tree: ast.Module) -> int:
    uses = _AnyUses()
    uses.visit(tree)
    return uses.count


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
