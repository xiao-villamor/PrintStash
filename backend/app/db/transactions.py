"""Transaction ownership for product operations using an existing session."""

import time
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import text
from sqlmodel import Session

from app.core.execution_scope import current_execution
from app.core.logging import get_logger

logger = get_logger(__name__)

# A writer wait this long is worth a log line naming who waited.
_SLOW_WRITER_WAIT_SECONDS = 0.25
# The metric label for writes made outside any Job (requests, startup).
_OUTSIDE_JOBS = "none"


@contextmanager
def rollback_on_failure(session: Session) -> Iterator[None]:
    """The operation commits; any failed exit rolls back its pending SQL.

    This deliberately does not begin a nested transaction or commit on exit.
    The caller may already have opened a transaction while resolving authority.
    No storage compensation is implied by a database rollback.
    """
    try:
        yield
    except BaseException:
        session.rollback()
        raise


def begin_write(session: Session, *, immediate: bool = False) -> None:
    # sqlite3's legacy mode starts transactions for ordinary DML, but not for
    # WITH ... INSERT or SAVEPOINT. SQLAlchemy's logical transaction alone does
    # not protect those writes from committing before a caller rollback.
    connection = session.connection()
    if connection.dialect.name != "sqlite":
        return
    driver = connection.connection.driver_connection
    assert driver is not None
    if not driver.in_transaction:
        # Read-dependent mutations can reserve the writer before taking a WAL
        # snapshot, avoiding an impossible read-to-write upgrade after a commit
        # on another connection. Existing caller transactions remain untouched.
        if not immediate:
            connection.exec_driver_sql("BEGIN")
            return
        started = time.monotonic()
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        _record_writer_wait(time.monotonic() - started)


@contextmanager
def read_snapshot(session: Session) -> Iterator[bool]:
    """Hold one read snapshot for the block; yield whether it is held.

    A read built from several statements must see one catalog state while a
    scan commits dozens of times a second. The block ends its transaction, so a
    pooled connection never keeps an old snapshot. It is read-only: a write
    inside it raises. A caller transaction that has written keeps its own
    consistency checks and gets no new snapshot (False).

    SQLite: sqlite3's legacy mode runs each SELECT in its own implicit
    transaction. A deferred BEGIN makes the block's first read pin a WAL
    snapshot that every later read in the block shares.

    PostgreSQL: read committed gives each statement its own snapshot. The block
    runs in a REPEATABLE READ, READ ONLY transaction instead. A caller
    transaction that only read (authentication loads the user through the
    request's session) is ended first; committing it changes nothing, and its
    loaded objects are kept rather than expired.
    """
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        with _postgres_snapshot(session) as held:
            yield held
        return
    connection = session.connection()
    if dialect != "sqlite":
        yield False
        return
    driver = connection.connection.driver_connection
    if driver is None:
        raise RuntimeError("sqlite_connection_detached")
    if driver.in_transaction:
        yield False
        return
    changes = driver.total_changes
    connection.exec_driver_sql("BEGIN")
    try:
        yield True
    finally:
        wrote = driver.total_changes != changes
        if driver.in_transaction:
            connection.exec_driver_sql("ROLLBACK")
        if wrote:
            raise RuntimeError("read_snapshot_write")


@contextmanager
def _postgres_snapshot(session: Session) -> Iterator[bool]:
    if (
        session.new
        or session.dirty
        or session.deleted
        or session.in_nested_transaction()
    ):
        yield False
        return
    if session.in_transaction():
        wrote = session.execute(
            text("SELECT txid_current_if_assigned() IS NOT NULL")
        ).scalar_one()
        if wrote:
            yield False
            return
        _end_read_transaction(session)
    session.connection(
        execution_options={
            "isolation_level": "REPEATABLE READ",
            "postgresql_readonly": True,
        }
    )
    try:
        yield True
    except BaseException:
        session.rollback()
        raise
    # Read-only: the commit only ends the snapshot and returns the connection,
    # whose isolation and read-only mode the pool resets.
    _end_read_transaction(session)


def _end_read_transaction(session: Session) -> None:
    """Commit a transaction that wrote nothing, keeping its loaded objects."""
    expire = session.expire_on_commit
    session.expire_on_commit = False
    try:
        session.commit()
    finally:
        session.expire_on_commit = expire


def _record_writer_wait(seconds: float) -> None:
    from app.core.metrics import record_writer_wait

    execution = current_execution()
    record_writer_wait(
        execution.definition if execution is not None else _OUTSIDE_JOBS, seconds
    )
    if seconds >= _SLOW_WRITER_WAIT_SECONDS:
        logger.info(
            "sqlite_writer_wait seconds=%.3f job_id=%s execution_id=%s definition=%s",
            seconds,
            execution.job_id if execution is not None else None,
            execution.execution_id if execution is not None else None,
            execution.definition if execution is not None else None,
        )
