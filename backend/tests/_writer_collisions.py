"""Record an application call that writes on a second SQLite connection.

SQLite lets one connection write at a time. A call that writes on one session
and, before committing it, writes on another waits for a lock only it can
release: production answers "database is locked" once the busy timeout ends.
Most tests share one in-memory connection between all sessions, so the same
call passes there. A paired browser could not send a file from 0.14.0 to 0.17.1
while its integration test stayed green.

The recorder watches every SQLite engine in the process. It keeps the first
uncommitted write of each connection with the outermost application call that
made it, and reports a write on another connection to the same database while
that call is still running. A test holding a session open is not such a call,
and neither is a write that a test's own stand-in makes to simulate a race.

It cannot see a request whose dependency and endpoint write on different
threads, nor a write through ``engine.raw_connection()`` or to a database
SQLAlchemy does not manage.

Watching must not change what a call does. Holding its frame would keep its local
variables alive after it returns, and a row that should be read again would still be
in the session. So a call is known by a marker that lives and dies with its frame.

``KNOWN_DEFECTS`` names the application calls that still collide, each with the
work that fixes it. An import publishes its covers while its own rows are
uncommitted; delete that entry when the import commits first.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import CodeType, FrameType
from weakref import ReferenceType, WeakKeyDictionary, ref

from sqlalchemy import event
from sqlalchemy.engine import Connection, Engine

KNOWN_DEFECTS = {
    "modules/ingestion/library_transfer/import_covers.py:commit_with_covers": "PRI-181",
}

_TESTS = f"{Path(__file__).resolve().parent}/"
_APP = f"{Path(__file__).resolve().parents[1] / 'app'}/"
_RAW_WRITE = re.compile(
    r"\s*(?:INSERT|UPDATE|DELETE|REPLACE|CREATE|DROP|ALTER"
    r"|BEGIN\s+(?:IMMEDIATE|EXCLUSIVE)|WITH\b.*\b(?:INSERT|UPDATE|DELETE)\s)",
    re.I | re.S,
)
_SHOWN_CALLS = 6
_MARKER = "<writer collision marker>"


class WriterCollision(AssertionError):
    """An application call that a file-backed SQLite database would lock out."""


class Call:
    """The marker of one running application call."""


@dataclass(frozen=True)
class Write:
    """One write, with the application calls that led to it, innermost first."""

    statement: str
    calls: tuple[tuple[CodeType, int], ...]
    origin: ReferenceType[Call]
    database: object

    @property
    def names(self) -> list[str]:
        return [
            f"{code.co_filename.removeprefix(_APP)}:{code.co_name}"
            for code, _line in self.calls
        ]

    def __str__(self) -> str:
        shown = [
            f"    app/{code.co_filename.removeprefix(_APP)}:{line} {code.co_name}"
            for code, line in self.calls[:_SHOWN_CALLS]
        ]
        return "\n".join([f"  {' '.join(self.statement.split())[:120]}", *shown])


@dataclass(frozen=True)
class Collision:
    first: Write
    second: Write

    @property
    def known(self) -> bool:
        return not KNOWN_DEFECTS.keys().isdisjoint(self.second.names)

    def __str__(self) -> str:
        return (
            "One application call writes on two SQLite connections at once. On an "
            "installation the second write waits for the first until it fails with "
            '"database is locked"; the shared in-memory test database hides it.\n'
            f"Uncommitted write on the first connection:\n{self.first}\n"
            f"Write on the second connection:\n{self.second}\n"
            "Commit the first write before the second starts, make the second "
            "write first, or pass the first session to the code that writes second."
        )


class WriterCollisions:
    """The uncommitted writes of this process and the collisions among them."""

    def __init__(self) -> None:
        self._open: WeakKeyDictionary[Connection, Write] = WeakKeyDictionary()
        self._found: list[Collision] = []

    def install(self) -> None:
        event.listen(Engine, "before_cursor_execute", self._before_statement)
        event.listen(Engine, "commit", self._end)
        event.listen(Engine, "rollback", self._end)

    @contextmanager
    def refused(self) -> Iterator[None]:
        """Raise when the block ends if an unknown collision happened in it."""
        self._reset()
        try:
            yield
        finally:
            found = [collision for collision in self._found if not collision.known]
            self._reset()
        if found:
            raise WriterCollision(str(found[0]))

    def _reset(self) -> None:
        self._open.clear()
        self._found.clear()

    def _end(self, conn: Connection) -> None:
        self._open.pop(conn, None)

    def _before_statement(
        self, conn, cursor, statement, parameters, context, executemany
    ) -> None:
        if not (
            context is not None
            and (context.isinsert or context.isupdate or context.isdelete)
        ) and not _RAW_WRITE.match(statement):
            return
        if conn.dialect.name != "sqlite":
            return
        held = self._open.get(conn)
        if held is not None and not _is_running(held):
            held = None
        others = [
            write for other, write in list(self._open.items()) if other is not conn
        ]
        if held is not None and not others:
            return
        write = _application_write(conn, statement)
        if write is None:
            return
        self._found.extend(
            Collision(first, write)
            for first in others
            if first.origin == write.origin and first.database == write.database
        )
        isolation = conn.get_execution_options().get("isolation_level")
        if held is None and isolation != "AUTOCOMMIT":
            self._open[conn] = write


def _is_running(write: Write) -> bool:
    """Whether the call that made the write is still on this thread's stack."""
    call = write.origin()
    outermost, _line = write.calls[-1]
    frame: FrameType | None = sys._getframe(1)
    while call is not None and frame is not None:
        if frame.f_code is outermost and frame.f_locals.get(_MARKER) is call:
            return True
        frame = frame.f_back
    return False


def _mark(frame: FrameType) -> ReferenceType[Call]:
    call = frame.f_locals.get(_MARKER)
    if call is None:
        call = frame.f_locals[_MARKER] = Call()
    return ref(call)


def _application_write(conn: Connection, statement: str) -> Write | None:
    """Describe the write, or nothing when a test made it."""
    calls: list[tuple[CodeType, int]] = []
    origin: FrameType | None = None
    for frame in _project_frames(sys._getframe(1)):
        if frame.f_code.co_filename.startswith(_TESTS):
            break
        calls.append((frame.f_code, frame.f_lineno))
        origin = frame
    if origin is None:
        return None
    return Write(statement, tuple(calls), _mark(origin), _database(conn))


def _project_frames(frame: FrameType | None) -> Iterator[FrameType]:
    while frame is not None:
        filename = frame.f_code.co_filename
        if filename.startswith(_APP) or (
            filename.startswith(_TESTS) and filename != __file__
        ):
            yield frame
        frame = frame.f_back


def _database(conn: Connection) -> object:
    """The file, or the pool that owns an in-memory database."""
    name = conn.engine.url.database
    return name if name and name != ":memory:" else conn.engine.pool


COLLISIONS = WriterCollisions()
