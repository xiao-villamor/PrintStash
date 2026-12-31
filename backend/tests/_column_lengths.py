"""Refuse a SQLite write that PostgreSQL would reject for its length.

SQLite stores any string in a ``VARCHAR(n)`` column. PostgreSQL raises
``StringDataRightTruncation`` once a value is longer than ``n`` characters.
Discussion #633 was that gap: a NAS folder name longer than 128 characters
scanned on every SQLite test and failed on the first PostgreSQL installation
that met it.

The guard runs on every SQLite engine in the test process. It reads the
INSERT and UPDATE value parameters SQLAlchemy binds to a column, which covers
ORM flushes, Core statements and executemany batches alike, and raises
:class:`ColumnLengthExceeded` when one would not fit. It mirrors PostgreSQL's
rule exactly: the excess characters of a too-long value are an error unless
every one of them is a space, which PostgreSQL silently drops.

What it cannot see is a value computed by SQL itself (``SET path = :new ||
substr(path, …)``). Code that builds a bounded value in SQL validates the
result's length before it writes.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import String, TypeDecorator, event
from sqlalchemy.engine import Engine
from sqlalchemy.sql.elements import BindParameter


class ColumnLengthExceeded(AssertionError):
    """A write PostgreSQL rejects with ``value too long for type character varying``."""

    def __init__(self, table: str, column: str, limit: int, actual: int) -> None:
        self.table = table
        self.column = column
        self.limit = limit
        self.actual = actual
        super().__init__(
            f"{table}.{column} is VARCHAR({limit}) but the write carries {actual} "
            "characters. SQLite stores it; PostgreSQL raises "
            "StringDataRightTruncation. Widen the column with a migration, or "
            "validate the value where it enters the system."
        )


def exceeds(value: str, limit: int) -> bool:
    """PostgreSQL's rule: excess characters are an error unless all spaces."""
    return len(value) > limit and value[limit:].strip(" ") != ""


def _bounded_value_binds(compiled: Any) -> list[tuple[str, BindParameter, int]]:
    binds = []
    for bind, name in compiled.bind_names.items():
        bind_type = bind.type
        # SQLModel's AutoString, and our own column types, decorate String.
        while isinstance(bind_type, TypeDecorator):
            bind_type = bind_type.impl_instance
        # ``_is_crud`` marks the parameters SQLAlchemy creates for INSERT
        # values and UPDATE SET clauses, typed with their target column. A
        # WHERE comparison against a longer literal is legal in PostgreSQL.
        if (
            getattr(bind, "_is_crud", False)
            and isinstance(bind_type, String)
            and bind_type.length is not None
        ):
            binds.append((name, bind, bind_type.length))
    return binds


def _check(conn, cursor, statement, parameters, context, executemany) -> None:
    if context is None or conn.dialect.name != "sqlite":
        return
    compiled = context.compiled
    if compiled is None or not (context.isinsert or context.isupdate):
        return
    # insertmanyvalues calls this once per batch with the same context.
    if getattr(context, "_printstash_lengths_checked", False):
        return
    context._printstash_lengths_checked = True
    binds = _bounded_value_binds(compiled)
    if not binds:
        return
    table = compiled.statement.table
    for row in context.compiled_parameters:
        for name, bind, limit in binds:
            value = row.get(name)
            if isinstance(value, str) and exceeds(value, limit):
                raise ColumnLengthExceeded(
                    table.name, _column_name(table, bind), limit, len(value)
                )


def _column_name(table: Any, bind: BindParameter) -> str:
    # A value bind carries its target column's own type object.
    for column in table.columns:
        if column.type is bind.type:
            return column.name
    return bind.key


def install() -> None:
    """Check every SQLite engine this process creates or has created."""
    if not event.contains(Engine, "before_cursor_execute", _check):
        event.listen(Engine, "before_cursor_execute", _check)
