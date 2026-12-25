"""The SQLite dialect every engine of the process uses.

Python's ``sqlite3`` recognizes a write by its first word. SQLAlchemy puts a
common table expression in front of the statement that reads it, so an UPDATE,
DELETE or INSERT scoped by one starts with WITH: the driver then opens no
transaction, a rollback undoes nothing, and the row count is always -1. This
dialect opens the transaction and counts the rows for those statements, as
PostgreSQL does, so no caller has to know which of its scopes compile to one.

It covers single statements built with SQLAlchemy on a synchronous engine. Textual
SQL and a batch of parameter sets still need ``begin_write`` before a WITH.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from sqlalchemy.dialects import registry
from sqlalchemy.dialects.sqlite.base import SQLiteExecutionContext
from sqlalchemy.dialects.sqlite.pysqlite import SQLiteDialect_pysqlite

if TYPE_CHECKING:
    from sqlalchemy.engine.interfaces import (
        DBAPICursor,
        ExecutionContext,
        _DBAPISingleExecuteParams,
    )


class _CountingContext(SQLiteExecutionContext):
    """Holds the row count the driver could not report."""

    counted_rows: int | None = None

    @property
    def rowcount(self) -> int:
        if self.counted_rows is not None:
            return self.counted_rows
        return super().rowcount


class PrintStashSQLiteDialect(SQLiteDialect_pysqlite):
    supports_statement_cache = True
    execution_ctx_cls = _CountingContext

    def do_execute(
        self,
        cursor: DBAPICursor,
        statement: str,
        parameters: _DBAPISingleExecuteParams | None,
        context: ExecutionContext | None = None,
    ) -> None:
        if not isinstance(context, _CountingContext) or not (
            _starts_with_scope(statement)
            and (context.isupdate or context.isdelete or context.isinsert)
        ):
            super().do_execute(cursor, statement, parameters, context)
            return
        driver: sqlite3.Connection = cursor.connection
        if driver.isolation_level is not None and not driver.in_transaction:
            driver.execute("BEGIN")
        super().do_execute(cursor, statement, parameters, context)
        if cursor.description is None:
            (context.counted_rows,) = driver.execute("SELECT changes()").fetchone()


def _starts_with_scope(statement: str) -> bool:
    return statement.lstrip()[:4].upper() == "WITH"


def register() -> None:
    """Make every ``sqlite://`` engine created from here on use this dialect."""
    for name in ("sqlite", "sqlite.pysqlite"):
        registry.register(name, __name__, PrintStashSQLiteDialect.__name__)
