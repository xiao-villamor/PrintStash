"""How often a module steps outside the type checker.

``Any`` and an ignore comment have the same effect: whatever follows is accepted
unread. ``Any`` is counted by the name it is bound to in the syntax tree, so an
import under another name, ``typing.Any`` and a quoted annotation count like any
other use. The import itself does not, and neither does another library's ``Any``.
"""

import ast
import io
import re
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass

TYPING = ("typing", "typing_extensions")
IGNORE = re.compile(r"\b(?:type|pyright|ty):\s*ignore\b")


@dataclass(frozen=True)
class Escapes:
    any: int = 0
    ignores: int = 0


def _last_name(node: ast.expr) -> str | None:
    match node:
        case ast.Name(id=name) | ast.Attribute(attr=name):
            return name
    return None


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
            case ast.Call(func=func, args=[target, *_]) if _last_name(func) == "cast":
                yield target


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
            case ast.ImportFrom(module=module, names=aliases) if module in TYPING:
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

    return used(tree) + sum(
        used(quoted)
        for expression in _type_expressions(tree)
        for quoted in _quoted(expression)
    )


def _count_ignores(source: str) -> int:
    return sum(
        len(IGNORE.findall(token.string))
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT
    )


def escapes(source: str) -> Escapes:
    return Escapes(any=_count_any(ast.parse(source)), ignores=_count_ignores(source))
