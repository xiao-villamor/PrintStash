"""Reduce collisions between writers sharing a synchronous SQLite engine."""

import sqlite3
from threading import Lock

from sqlalchemy import event
from sqlalchemy.engine import Connection, Engine, ExceptionContext
from sqlalchemy.engine.default import DefaultExecutionContext


def coordinate_sqlite_writers(engine: Engine, busy_timeout_ms: int) -> None:
    """Let one local writer approach SQLite at a time during short bursts.

    SQLite backs off between lock attempts. A stream of newer writers can take
    the lock while an earlier contender sleeps. A local handoff wakes a waiter
    directly. It is only a hint, bounded so a slow or external writer cannot
    stall admission. SQLite still arbitrates every write, including timeouts.
    """
    writers = _LocalWriters(busy_timeout_ms)
    event.listen(engine, "before_cursor_execute", writers.before_statement)
    event.listen(engine, "commit", writers.end_transaction)
    event.listen(engine, "rollback", writers.end_transaction)
    event.listen(engine, "handle_error", writers.failed_statement)
    for boundary in ("invalidate", "detach", "checkin"):
        event.listen(engine, boundary, writers.release)


class _LocalWriters:
    def __init__(self, busy_timeout_ms: int) -> None:
        self._turn = Lock()
        self._owner: sqlite3.Connection | None = None
        self._timeout = min(0.25, busy_timeout_ms / 1000)

    def before_statement(
        self,
        connection: Connection,
        cursor: sqlite3.Cursor,
        statement: str,
        parameters: object,
        context: DefaultExecutionContext | None,
        executemany: bool,
    ) -> None:
        # Cover both begin_write(immediate=True) and sqlite3's implicit
        # transaction on the first DML. Never queue a caller holding a snapshot.
        if statement != "BEGIN IMMEDIATE" and not (
            context is not None
            and (context.isinsert or context.isupdate or context.isdelete)
        ):
            return
        driver = cursor.connection
        if (
            driver.in_transaction
            or driver.isolation_level is None
            or driver is self._owner
        ):
            return
        if self._turn.acquire(timeout=self._timeout):
            self._owner = driver

    def end_transaction(self, connection: Connection) -> None:
        # These events run just before DB-API commit/rollback. The next writer
        # must still obtain SQLite's lock before it can change any data.
        if not connection.closed and not connection.invalidated:
            self.release(connection.connection.driver_connection)

    def failed_statement(self, context: ExceptionContext) -> None:
        if context.connection is not None:
            self.end_transaction(context.connection)

    def release(self, driver: object | None, *_: object) -> None:
        # A writer that timed out locally may finish while another owns the turn.
        if driver is not None and driver is self._owner:
            self._owner = None
            self._turn.release()
