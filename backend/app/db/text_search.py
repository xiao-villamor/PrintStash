"""Case-insensitive text matching that treats every alphabet alike.

SQLite's own ``lower()``, and therefore ``ILIKE`` on it, folds only A to Z. Each
SQLite connection gets a Unicode fold for the searches that need one. PostgreSQL
already folds by the database locale.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import ColumnElement, SQLColumnExpression, String, literal
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.functions import FunctionElement

_SQLITE_FOLD = "printstash_casefold"


def _casefold(value: object) -> object:
    return value.casefold() if isinstance(value, str) else value


def register_sqlite_text_functions(connection: Any) -> None:
    """Install the Unicode fold on one sync or async SQLite connection."""
    connection.create_function(_SQLITE_FOLD, 1, _casefold, deterministic=True)


class _folded(FunctionElement[str]):
    """Text folded for comparison without regard to case."""

    type = String()
    inherit_cache = True


@compiles(_folded)
def _compile_folded(element: _folded, compiler: Any, **kw: Any) -> str:
    return f"lower({compiler.process(element.clauses, **kw)})"


@compiles(_folded, "sqlite")
def _compile_folded_sqlite(element: _folded, compiler: Any, **kw: Any) -> str:
    return f"{_SQLITE_FOLD}({compiler.process(element.clauses, **kw)})"


def contains_text(
    expression: SQLColumnExpression[Any], needle: str
) -> ColumnElement[bool]:
    """Whether the text holds *needle* literally, in any case.

    An ASCII needle keeps the engine's built-in fold, which costs a large library
    nothing extra per row.
    """
    if needle.isascii():
        return expression.icontains(needle, autoescape=True)
    escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return _folded(expression).like(_folded(literal(f"%{escaped}%")), escape="\\")
