"""Let a test's SQLite files skip the wait for the disk.

SQLite forces every commit to the disk unless a connection says otherwise, and
in Alembic each DDL statement is a commit. A database built for one test does
not outlive it, and no test in this process can observe a power loss, so that
wait proves nothing: it was most of the time a new schema took.

Only a connection that nobody configured is changed. The application's own
engines choose their level, and keep it.
"""

from __future__ import annotations

import sqlite3
from contextlib import suppress

from sqlalchemy import event
from sqlalchemy.engine import Engine

_SQLITE_DEFAULT = (2,)


def _skip_the_disk(connection: object, _record: object) -> None:
    """A file SQLite cannot read reports it at its first statement, as before."""
    if not isinstance(connection, sqlite3.Connection):
        return
    with suppress(sqlite3.DatabaseError):
        if connection.execute("PRAGMA synchronous").fetchone() == _SQLITE_DEFAULT:
            connection.execute("PRAGMA synchronous=OFF").close()


def install() -> None:
    """Cover every engine this process creates or has created."""
    if not event.contains(Engine, "connect", _skip_the_disk):
        event.listen(Engine, "connect", _skip_the_disk)
