"""Text matching that ignores case and accents in every alphabet.

SQLite's own ``lower()``, and therefore ``ILIKE`` on it, folds only A to Z. Each
SQLite connection gets the fold search uses for the text that needs one.
PostgreSQL spells the same fold out in SQL.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from printstash_core.search.folding import APOSTROPHES, fold
from sqlalchemy import (
    Boolean,
    ColumnElement,
    SQLColumnExpression,
    String,
    and_,
    or_,
)
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.functions import FunctionElement

_SQLITE_FOLD = "printstash_casefold"


type _SqliteValue = str | bytes | int | float | None


class _SqliteConnection(Protocol):
    """What the sync driver and SQLAlchemy's async adapter share."""

    def create_function(
        self,
        name: str,
        narg: int,
        func: Callable[[_SqliteValue], _SqliteValue],
        /,
        *,
        deterministic: bool = False,
    ) -> object: ...


def _casefold(value: _SqliteValue) -> _SqliteValue:
    return fold(value) if isinstance(value, str) else value


def register_sqlite_text_functions(connection: _SqliteConnection) -> None:
    """Install the Unicode fold on one sync or async SQLite connection."""
    connection.create_function(_SQLITE_FOLD, 1, _casefold, deterministic=True)


class folded_text(FunctionElement[str]):
    """Text folded for comparison without regard to case or accents."""

    type = String()
    inherit_cache = True


@compiles(folded_text)
def _compile_folded(element: folded_text, compiler: SQLCompiler, **kw: object) -> str:
    text = f"normalize({compiler.process(element.clauses, **kw)}, NFD)"
    plain = f"regexp_replace({text}, '[\\u0300-\\u036f]', '', 'g')"
    apostrophes = "''" * len(APOSTROPHES)
    return (
        f"replace(lower(translate(normalize({plain}, NFC), "
        f"'{APOSTROPHES}', '{apostrophes}')), 'ß', 'ss')"
    )


@compiles(folded_text, "sqlite")
def _compile_folded_sqlite(
    element: folded_text, compiler: SQLCompiler, **kw: object
) -> str:
    return f"{_SQLITE_FOLD}({compiler.process(element.clauses, **kw)})"


class _beyond_ascii(FunctionElement[bool]):
    """Whether the text holds a character the engine's own fold may miss."""

    type = Boolean()
    inherit_cache = True


@compiles(_beyond_ascii)
def _compile_beyond_ascii(
    element: _beyond_ascii, compiler: SQLCompiler, **kw: object
) -> str:
    return f"({compiler.process(element.clauses, **kw)} ~ '[^\\x01-\\x7f]')"


@compiles(_beyond_ascii, "sqlite")
def _compile_beyond_ascii_sqlite(
    element: _beyond_ascii, compiler: SQLCompiler, **kw: object
) -> str:
    return f"({compiler.process(element.clauses, **kw)} GLOB '*[^ -~]*')"


def contains_text(
    expression: SQLColumnExpression[str | None], needle: str
) -> ColumnElement[bool]:
    """Whether the text holds *needle* literally, in any case, accented or not.

    ASCII text keeps the engine's built-in fold, which costs a large library
    nothing extra per row.
    """
    plain = fold(needle)
    folded = and_(
        _beyond_ascii(expression),
        folded_text(expression).contains(plain, autoescape=True),
    )
    if not plain.isascii():
        return folded
    return or_(expression.icontains(plain, autoescape=True), folded)
