"""Consistent database snapshots and their temporary engine lifecycle."""

from __future__ import annotations

import os
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import text
from sqlalchemy.engine.url import make_url
from sqlmodel import create_engine

from app.core.config import settings
from app.core.logging import get_logger
from app.db.session import get_engine, get_session_factory
from app.modules.backups.backup.contracts import (
    DatabaseBackupCapability,
    DatabaseBackupNotSupportedError,
)

logger = get_logger(__name__)


def database_backup_capability() -> DatabaseBackupCapability:
    """Describe the integrated database snapshot contract without exposing its URL."""
    backend = make_url(settings.db_url).get_backend_name()
    supported = backend == "postgresql" or (
        backend == "sqlite" and _db_path() is not None
    )
    return DatabaseBackupCapability(
        database_backend=backend,
        create_supported=supported,
        restore_supported=supported,
    )


def require_database_backup_support(*, restore: bool = False) -> None:
    """Refuse an operation the configured database has no snapshot adapter for."""
    capability = database_backup_capability()
    supported = capability.restore_supported if restore else capability.create_supported
    if not supported:
        raise DatabaseBackupNotSupportedError("database_backup_not_supported")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _db_path() -> Path | None:
    from app.core.config import _sqlite_db_path as resolve_db

    return resolve_db(settings.db_url)


def database_snapshot_size() -> int:
    """Conservative durable DB size for admission before building a snapshot."""
    db_path = _db_path()
    if db_path is not None:
        wal = Path(str(db_path) + "-wal")
        return db_path.stat().st_size + (wal.stat().st_size if wal.exists() else 0)
    if make_url(settings.db_url).get_backend_name() == "postgresql":
        with get_session_factory().scoped_session() as session:
            size = session.execute(
                text(
                    "SELECT COALESCE(SUM(pg_total_relation_size(quote_ident(schemaname)||'.'||quote_ident(tablename))),0) FROM pg_tables WHERE schemaname=current_schema()"
                )
            ).scalar_one()
        return int(size) * 2
    return 0


def validate_sqlite_snapshot(path: Path) -> None:
    """Refuse a database file that SQLite finds damaged."""
    with closing(sqlite3.connect(path)) as connection:
        result = connection.execute("PRAGMA integrity_check").fetchone()
    if result != ("ok",):
        raise RuntimeError("sqlite_snapshot_integrity_check_failed")


@contextmanager
def sqlite_snapshot_file() -> Iterator[Path]:
    """Yield a portable SQLite snapshot from either supported database engine."""
    db_path = _db_path()
    postgres = make_url(settings.db_url).get_backend_name() == "postgresql"
    if db_path is None and not postgres:
        raise RuntimeError("database is not a file-based SQLite database")
    if db_path is not None and not db_path.is_file():
        raise FileNotFoundError(db_path)

    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    fd, raw_name = tempfile.mkstemp(
        prefix=".printstash-db-snapshot-",
        suffix=".sqlite3",
        dir=settings.backup_dir,
    )
    os.close(fd)
    snapshot_path = Path(raw_name)
    try:
        if db_path is None:
            from app.modules.administration.database_transfer import snapshot_postgres

            destination = create_engine(
                f"sqlite:///{snapshot_path}", hide_parameters=True
            )
            try:
                with get_session_factory().scoped_session() as session:
                    source = session.get_bind().engine
                snapshot_postgres(source, destination)
            finally:
                destination.dispose()
            validate_sqlite_snapshot(snapshot_path)
            yield snapshot_path
            return
        with (
            closing(sqlite3.connect(db_path, timeout=30)) as source,
            closing(sqlite3.connect(snapshot_path, timeout=30)) as destination,
        ):
            source.execute("PRAGMA query_only=ON")
            source.backup(destination)
        validate_sqlite_snapshot(snapshot_path)
        yield snapshot_path
    finally:
        snapshot_path.unlink(missing_ok=True)


def _backup_sqlite_copy() -> bytes:
    """Compatibility helper; production backup streams the snapshot file."""
    with sqlite_snapshot_file() as snapshot_path:
        return snapshot_path.read_bytes()


def _dispose_session_engine() -> None:
    factory = get_session_factory()
    dispose = getattr(factory, "dispose", None)
    if callable(dispose):
        dispose()
    else:  # Compatibility for third-party SessionFactory implementations.
        get_engine().dispose()


def restore_database_from_path(source_path: Path) -> None:
    """Put a checked snapshot in the place of the live database."""
    db_path = _db_path()
    postgres = make_url(settings.db_url).get_backend_name() == "postgresql"
    if db_path is None and not postgres:
        raise RuntimeError("cannot restore to non-file database")
    validate_sqlite_snapshot(source_path)

    # Close idle pooled connections before and after the online copy. Checked
    # out read connections remain safe: SQLite coordinates them with the backup
    # transaction instead of replaying a stale sidecar over a raw file swap.
    _dispose_session_engine()
    try:
        if db_path is None:
            from app.modules.administration.database_transfer import restore_postgres

            source = create_engine(f"sqlite:///{source_path}", hide_parameters=True)
            try:
                with get_session_factory().scoped_session() as session:
                    target = session.get_bind().engine
                restore_postgres(source, target)
            finally:
                source.dispose()
            return
        with (
            closing(sqlite3.connect(source_path, timeout=30)) as source,
            closing(sqlite3.connect(db_path, timeout=30)) as destination,
        ):
            source.execute("PRAGMA query_only=ON")
            source.backup(destination)
            if destination.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise RuntimeError("restored_database_integrity_check_failed")
    finally:
        _dispose_session_engine()


def _restore_database(db_data: bytes) -> None:
    """Compatibility wrapper for callers/tests that still provide bytes."""
    if (
        _db_path() is None
        and make_url(settings.db_url).get_backend_name() != "postgresql"
    ):
        raise RuntimeError("cannot restore to non-file database")
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    fd, raw_name = tempfile.mkstemp(
        prefix=".printstash-restore-db-",
        suffix=".sqlite3",
        dir=settings.backup_dir,
    )
    os.close(fd)
    source_path = Path(raw_name)
    try:
        source_path.write_bytes(db_data)
        restore_database_from_path(source_path)
    finally:
        source_path.unlink(missing_ok=True)
