"""Deterministic SQLite instruction counts for bounded-query regressions."""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from sqlite3 import Connection

from sqlalchemy.orm import Session


@dataclass
class Work:
    instructions: int = 0


@contextmanager
def sqlite_work(session: Session, *, exact: bool = False) -> Generator[Work]:
    connection = session.connection().connection.driver_connection
    assert isinstance(connection, Connection)
    work = Work()
    interval = 1 if exact else 100

    def progress() -> int:
        work.instructions += interval
        return 0

    connection.set_progress_handler(progress, interval)
    try:
        yield work
    finally:
        connection.set_progress_handler(None, 0)


@contextmanager
def query_plans(session):
    """Collect the plan of every read the block runs, explained once it exits.

    Explaining afterwards keeps diagnostics out of a nested ``sqlite_work``
    count. The trace callback sees the SQL exactly as SQLite ran it.
    """
    connection = session.connection().connection.driver_connection
    statements: list[str] = []
    plans: list[str] = []
    connection.set_trace_callback(statements.append)
    try:
        yield plans
    finally:
        connection.set_trace_callback(None)
    plans.extend(
        row[3]
        for statement in statements
        if statement.lstrip().upper().startswith(("SELECT", "WITH"))
        for row in connection.execute("EXPLAIN QUERY PLAN " + statement).fetchall()
    )
