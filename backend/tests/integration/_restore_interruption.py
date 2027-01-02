"""Stop a restore at any durable step and look at what a restart would find.

``DurableSteps`` numbers every call that can change the vault on disk: opening a
file for writing, each half of a raw write, flushing a buffered file, fsync, link,
rename, unlink, directory changes, SQLite commits and online backups, DuckDB
commits. The numbering comes from watching a run, so a step added to the restore
later is one more place to stop.

Stopping raises ``ProcessDied``. It is a ``BaseException`` that no handler can
answer by touching the vault: from then on every durable call raises it again, so
the cleanup in ``finally`` blocks leaves the disk alone, as a dead process would.

``FullDisk`` uses the same numbers for a process that lives on: the step has no
room, its caller gets the error and may clean up, record and try again.

A dead process keeps what the kernel already has, so fsync is numbered but not
paid for: what it protects from a power cut is checked by order, not by timing.
"""

from __future__ import annotations

import builtins
import errno
import fcntl
import hashlib
import io
import json
import os
import shutil
import sqlite3
import threading
from collections.abc import Callable, Generator
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from sqlite3 import dbapi2
from typing import Any
from unittest.mock import patch

import duckdb
from pydantic import SecretStr
from sqlmodel import Session, col, delete, select

from alembic import command
from app.core.config import _overlay, settings
from app.core.telemetry_sampling import TelemetryInterval
from app.core.time import utcnow
from app.db.migrate import _alembic_config
from app.db.models import (
    ApiKey,
    File,
    Model,
    OwnedStorageObject,
    PrintJob,
    PrintJobState,
    RefreshToken,
    StorageObjectState,
)
from app.db.models.energy import EnergyConnection, EnergyHealth, EnergyWork
from app.db.session import get_session_factory
from app.modules.administration.config_repository import get_or_create
from app.modules.analytics import duckdb_projection
from app.modules.analytics.telemetry import append_duckdb, from_snapshot
from app.modules.backups.backup import creation, recovery, restore
from app.modules.storage import capacity
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import _receipt
from app.runtime import maintenance
from tests.factories import (
    a_stored_gcode_artifact,
    build_print_job,
    build_printer,
    build_user,
)
from tests.factories.energy_meters import Meter
from tests.integration._backup_harness import BackupEnv

_OPERATION_RECORDS = {
    "alembic_version",
    "audit_logs",
    "capacity_admission_events",
    "capacity_locks",
    "capacity_reservations",
    "library_revision",
    "owned_storage_objects",
    "restore_markers",
}
ANALYTICS = "analytics.duckdb"
_SQLITE_LOGS = ("-wal", "-shm")
_NEEDS_ROOM = {
    "create",
    "write",
    "finish write",
    "flush",
    "fsync",
    "link",
    "rename",
    "mkdir",
    "commit",
    "sqlite backup of",
}
_STAMPS = {"updated_at", "ended_at", "finished_at", "revoked_at"}
_WAYS_IN = {
    "session": "SELECT 1 FROM users WHERE auth_version = 0",
    "refresh token": "SELECT 1 FROM refresh_tokens WHERE NOT revoked",
    "API key": "SELECT 1 FROM api_keys WHERE revoked_at IS NULL",
    "queued print": (
        "SELECT 1 FROM print_jobs WHERE state = 'QUEUED' AND hold_reason IS NULL"
    ),
}
_SAMPLED = datetime(2026, 1, 15, 12, tzinfo=UTC)


class ProcessDied(BaseException):
    """The process stopped here. Nothing after this reaches the disk."""


def _die() -> None:
    raise ProcessDied


def _opened_path(fd: int) -> Path:
    """The path behind a descriptor, however the caller came by it."""
    get_path = getattr(fcntl, "F_GETPATH", None)
    if get_path is not None:
        raw = fcntl.fcntl(fd, get_path, b"\0" * 1024)
        return Path(os.fsdecode(raw.rstrip(b"\0")))
    return Path(os.readlink(f"/proc/self/fd/{fd}"))


class DurableSteps:
    """Number the durable calls under ``root`` and die before one of them."""

    def __init__(
        self,
        root: Path,
        *,
        die_before: int | None = None,
        die: Callable[[], None] = _die,
        observe: Callable[[], None] = lambda: None,
    ) -> None:
        self.root = root.resolve()
        self.names: list[str] = []
        self.dead = False
        self._die_before = die_before
        self._die = die
        self._observe = observe
        self._thread = threading.get_ident()

    def reach(self, action: str, path: Path) -> None:
        """Announce one durable call on ``path``; outside the root it is free.

        Deleting the logs of a staged database has no number: they are there only
        if the garbage collector has not closed its last connection yet.
        """
        if threading.get_ident() != self._thread:
            return
        try:
            place = path.relative_to(self.root)
        except ValueError:
            return
        if self.dead:
            raise ProcessDied
        if path.name.endswith(_SQLITE_LOGS):
            return
        if len(self.names) == self._die_before:
            self.dead = True
            self._die()
        self._observe()
        self.names.append(f"{action} {place}")

    def _path(self, target: Any, dir_fd: int | None = None) -> Path:
        if isinstance(target, int):
            return _opened_path(target)
        path = Path(os.fsdecode(target))
        if dir_fd is not None and not path.is_absolute():
            return _opened_path(dir_fd) / path
        return Path(os.path.abspath(path))

    @contextmanager
    def watch(self) -> Generator[DurableSteps]:
        """Route every durable call of this thread through ``reach``."""
        with (
            self._files(),
            patch.multiple(sqlite3, connect=self._sqlite(sqlite3.connect)),
            patch.multiple(dbapi2, connect=self._sqlite(dbapi2.connect)),
            patch.object(duckdb, "connect", self._duckdb(duckdb.connect)),
        ):
            yield self

    @contextmanager
    def _files(self) -> Generator[None]:
        real_open, real_write, real_mkdir = os.open, os.write, os.mkdir
        real_io_open = io.open

        def open_fd(path, flags, mode=0o777, *, dir_fd=None):
            target = self._path(path, dir_fd)
            if flags & os.O_TRUNC or (flags & os.O_CREAT and not target.exists()):
                self.reach("create", target)
            return real_open(path, flags, mode, dir_fd=dir_fd)

        def write(fd, data):
            target = self._path(fd)
            half = len(data) // 2
            self.reach("write", target)
            written = real_write(fd, data[:half])
            self.reach("finish write", target)
            return written + real_write(fd, data[half:])

        def open_file(file, mode="r", buffering=-1, *args, **kwargs):
            target = self._path(file)
            if not isinstance(file, int) and set(mode) & set("wax+"):
                self.reach("create", target)
            if set(mode) != {"w", "b"} or buffering == 0:
                return real_io_open(file, mode, buffering, *args, **kwargs)
            raw = real_io_open(file, mode, 0, *args, **kwargs)
            return _WatchedFile(self, target, raw)

        def mkdir(path, mode=0o777, *, dir_fd=None):
            target = self._path(path, dir_fd)
            if not target.exists():
                self.reach("mkdir", target)
            real_mkdir(path, mode, dir_fd=dir_fd)

        def simple(action, real):
            def call(path, *args, dir_fd=None, **kwargs):
                self.reach(action, self._path(path, dir_fd))
                if dir_fd is not None:
                    kwargs["dir_fd"] = dir_fd
                return real(path, *args, **kwargs)

            return call

        def pair(action, real):
            def call(src, dst, *, src_dir_fd=None, dst_dir_fd=None, **kwargs):
                self.reach(action, self._path(dst, dst_dir_fd))
                return real(
                    src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd, **kwargs
                )

            return call

        with (
            patch.multiple(
                os,
                open=open_fd,
                write=write,
                fsync=simple("fsync", lambda _fd: None),
                fdatasync=simple("fsync", lambda _fd: None),
                truncate=simple("truncate", os.truncate),
                ftruncate=simple("truncate", os.ftruncate),
                unlink=simple("unlink", os.unlink),
                remove=simple("unlink", os.remove),
                mkdir=mkdir,
                rmdir=simple("rmdir", os.rmdir),
                link=pair("link", os.link),
                rename=pair("rename", os.rename),
                replace=pair("rename", os.replace),
            ),
            patch.object(io, "open", open_file),
            patch.object(builtins, "open", open_file),
        ):
            yield

    def _sqlite(self, real: Callable[..., sqlite3.Connection]):
        steps = self

        def connect(database, *args, **kwargs):
            path = steps._path(database)

            class Watched(sqlite3.Connection):
                def commit(self):
                    if self.in_transaction:
                        steps.reach("commit", path)
                    super().commit()

                def __exit__(self, kind, error, trace):
                    if kind is None and self.in_transaction:
                        steps.reach("commit", path)
                    return super().__exit__(kind, error, trace)

                def backup(self, target, **options):
                    steps.reach("sqlite backup of", path)
                    super().backup(target, **options)

            return real(database, *args, factory=Watched, **kwargs)

        return connect

    def _duckdb(self, real: Callable[..., duckdb.DuckDBPyConnection]):
        def connect(database, *args, **kwargs):
            path = self._path(database)
            if not path.exists():
                self.reach("create", path)
            return _WatchedAnalytics(self, path, real(database, *args, **kwargs))

        return connect


class FullDisk(DurableSteps):
    """The disk has no room at one numbered step, or from it on.

    A write has two steps, so failing the first leaves nothing of it and failing
    the second leaves half.
    """

    def __init__(self, root: Path, *, full_at: int, stays_full: bool) -> None:
        super().__init__(root)
        self._full_at = full_at
        self._stays_full = stays_full
        self._freed = False

    def make_room(self) -> None:
        """For the pooled connections that outlive the attempt, as in a process."""
        self._freed = True

    @staticmethod
    def needs_room(name: str) -> bool:
        return name.rpartition(" ")[0] in _NEEDS_ROOM

    def reach(self, action: str, path: Path) -> None:
        number = len(self.names)
        super().reach(action, path)
        if self._freed or len(self.names) == number or action not in _NEEDS_ROOM:
            return
        if number == self._full_at or (self._stays_full and number > self._full_at):
            raise _no_room(action, path)


def _no_room(action: str, path: Path) -> Exception:
    """The error the owner of this file would raise."""
    if path.name == ANALYTICS and action == "commit":
        return duckdb.IOException("No space left on device")
    if action in {"commit", "sqlite backup of"}:
        return sqlite3.OperationalError("database or disk is full")
    return OSError(errno.ENOSPC, "No space left on device", str(path))


class _WatchedFile(io.BufferedWriter):
    """A file whose buffered bytes die with the process instead of being flushed."""

    def __init__(self, steps: DurableSteps, path: Path, raw: io.FileIO) -> None:
        super().__init__(raw)
        self._steps = steps
        self._path = path

    def close(self) -> None:
        if self.closed:
            return
        try:
            self._steps.reach("flush", self._path)
        except ProcessDied, OSError:
            self.raw.close()
            raise
        super().close()


class _WatchedAnalytics:
    def __init__(self, steps, path, engine) -> None:
        self._steps, self._path, self._engine = steps, path, engine

    def __getattr__(self, name: str) -> Any:
        return getattr(self._engine, name)

    def __enter__(self) -> _WatchedAnalytics:
        return self

    def __exit__(self, *_error: object) -> None:
        self._engine.close()

    def cursor(self) -> _WatchedAnalytics:
        return _WatchedAnalytics(self._steps, self._path, self._engine.cursor())

    def commit(self) -> None:
        self._steps.reach("commit", self._path)
        self._engine.commit()

    def rollback(self) -> None:
        if self._steps.dead:
            raise ProcessDied
        self._engine.rollback()


@dataclass(frozen=True)
class Installation:
    """What the vault holds, without the stamps that differ between two restores."""

    database: frozenset[str]
    blobs: frozenset[tuple[str, str]]
    telemetry: frozenset[tuple[object, ...]]


@dataclass(frozen=True)
class DiskImage:
    """Everything on disk that can change what the next start does.

    Two interruptions with the same image are the same interruption. Nonces, clock
    readings and random names are left out; so are the bytes in the staging folder,
    of which only the presence counts because recovery never reads them.
    """

    contents: Installation
    journal: tuple[str, ...]
    marked: bool
    claimed: bool
    files: frozenset[tuple[str, str]]


@dataclass(frozen=True)
class _Database:
    rows: frozenset[str]
    keys: tuple[str, ...]
    claims: tuple[str, ...]
    marker: str | None
    outcome: str | None
    ways_in: frozenset[str]


class RestorableVault:
    """A vault that moved on after its backup, and the disk to put back each time."""

    def __init__(self, env: BackupEnv, analytics: Path, backup_id: str) -> None:
        self.env = env
        self.analytics = analytics
        self.backup_id = backup_id
        self.held = False
        self._copies = env.root.with_name(f"{env.root.name}-read")
        self._copies.mkdir()
        self._databases_read: dict[int, _Database] = {}
        self._telemetry_read: dict[int, frozenset[tuple[object, ...]]] = {}
        self._versions: dict[Path, tuple[object, int]] = {}
        self.disconnect()
        on_disk = self._on_disk()
        self._databases = {
            path: path.read_bytes()
            for path in on_disk
            if self._is_database(path) and not path.name.endswith("-shm")
        }
        self._files = {
            path: (path.stat().st_ino, path.read_bytes())
            for path in on_disk
            if not self._is_database(path)
        }

    def restore(self, steps: DurableSteps | None = None) -> None:
        """What an administrator asks for."""
        with steps.watch() if steps is not None else nullcontext():
            restore.restore_backup(self.backup_id)

    def recover(self, steps: DurableSteps | None = None) -> bool:
        """Start again, and retry the restore if the start holds maintenance."""
        self.disconnect()
        maintenance.reset_for_tests()
        with steps.watch() if steps is not None else nullcontext():
            self.held = recovery.inspect_restore_recovery()
            assert maintenance.restore_in_progress() is self.held
            if self.held:
                restore.restore_backup(self.backup_id)
        return self.held

    def rewind(self) -> None:
        """Put the disk back, keeping the inodes that ownership receipts name."""
        self.disconnect()
        maintenance.reset_for_tests()
        for path in self._on_disk() - set(self._files):
            path.unlink()
        for path in self.env.backup_dir.glob(".printstash-restore-*"):
            shutil.rmtree(path)
        for path, content in self._databases.items():
            path.write_bytes(content)

    def disconnect(self) -> None:
        """Drop what only the memory of the previous process held."""
        get_session_factory().dispose()
        duckdb_projection.close_analytics_database()
        capacity.forget_transient_claims()

    def contents(self) -> Installation:
        database = self._database()
        return Installation(
            database.rows,
            frozenset((self._name(Path(key)), _digest(key)) for key in database.keys),
            self._telemetry(),
        )

    def outcome(self) -> str | None:
        """How the audit trail says the last restore ended."""
        return self._database().outcome

    def ways_in(self) -> frozenset[str]:
        """What the database accepts that a restore has to end or hold."""
        return self._database().ways_in

    def image(self) -> DiskImage:
        """What a process starting at this instant would find."""
        journal, nonce = self._journal()
        database = self._database()
        extra = {
            (str(path.parent.name), "partial")
            if path.name.startswith(".printstash-create-")
            else (self._name(path), _digest(path))
            for path in self._on_disk() - set(self._files)
            if path.is_relative_to(self.env.data_dir)
        }
        if any(self.env.backup_dir.glob(".printstash-restore-*")):
            extra.add(("staging", "present"))
        return DiskImage(
            contents=self.contents(),
            journal=journal,
            marked=nonce is not None and database.marker == nonce,
            claimed=bool(database.claims),
            files=frozenset(extra),
        )

    def lost_files(self) -> set[str]:
        """Files of the old installation that are gone, replaced or rewritten."""
        return {
            self._name(path)
            for path, (inode, content) in self._files.items()
            if not path.exists()
            or path.stat().st_ino != inode
            or path.read_bytes() != content
        }

    def leftovers(self) -> set[str]:
        """Files and folders that belong to no installation."""
        owned = {Path(key) for key in self._database().keys}
        hidden = set(self.env.backup_dir.glob(".*"))
        return {
            self._name(path)
            for path in (self._on_disk() | hidden) - owned - set(self._files)
            if not self._is_database(path)
        }

    def claims(self) -> tuple[str, ...]:
        """Room a restore reserved and has not released."""
        return self._database().claims

    def unproven_receipts(self) -> set[str]:
        """Objects the vault claims to own whose receipt does not match the disk."""
        with get_session_factory().scoped_session() as session:
            return {
                self._name(Path(row.key))
                for row in session.exec(
                    select(OwnedStorageObject).where(
                        OwnedStorageObject.state == StorageObjectState.COMMITTED
                    )
                )
                if not get_backend().creation_matches(_receipt(row))
            }

    def _journal(self) -> tuple[tuple[str, ...], str | None]:
        path = self.env.backup_dir / f".restore-{self.backup_id}.journal"
        if not path.exists():
            return (), None
        *lines, tail = path.read_bytes().split(b"\n")
        records = [json.loads(line) for line in lines]
        described = [
            f"{record['event']} {record.get('key')} {record.get('generation')}"
            for record in records
        ]
        if tail or not records:
            described.append("cut short" if tail else "empty")
        nonce = records[0]["operation_nonce"] if records else None
        return tuple(described), nonce

    def _database(self) -> _Database:
        """Read a copy, as recovery would open it, without touching the vault."""
        version = self._version(self.env.db_file)
        if version not in self._databases_read:
            with closing(sqlite3.connect(self._copy(self.env.db_file))) as db:
                self._databases_read[version] = _read_database(db)
        return self._databases_read[version]

    def _telemetry(self) -> frozenset[tuple[object, ...]]:
        if not self.analytics.exists():
            return frozenset()
        version = self._version(self.analytics)
        if version not in self._telemetry_read:
            with duckdb.connect(str(self._copy(self.analytics))) as analytics:
                self._telemetry_read[version] = frozenset(
                    analytics.execute("SELECT * FROM printer_telemetry").fetchall()
                )
        return self._telemetry_read[version]

    def _version(self, database: Path) -> int:
        """Identify the bytes of a database, hashing them only after a write."""
        parts = _parts(database)
        written = [
            (part.name, stat.st_ino, stat.st_size, stat.st_mtime_ns)
            for part in parts
            for stat in [part.stat()]
        ]
        known = self._versions.get(database)
        if known is not None and known[0] == written:
            return known[1]
        version = hash(tuple((part.name, part.read_bytes()) for part in parts))
        self._versions[database] = (written, version)
        return version

    def _copy(self, database: Path) -> Path:
        for old in self._copies.glob(f"{database.name}*"):
            old.unlink()
        for part in _parts(database):
            shutil.copyfile(part, self._copies / part.name)
        return self._copies / database.name

    def _on_disk(self) -> set[Path]:
        return {path for path in self.env.root.rglob("*") if not path.is_dir()}

    def _is_database(self, path: Path) -> bool:
        """The databases, with the logs their engines keep next to them."""
        return path.name.startswith((self.env.db_file.name, self.analytics.name))

    def _name(self, path: Path) -> str:
        return str(path.relative_to(self.env.root))


def _parts(database: Path) -> list[Path]:
    """A database and the write-ahead log its engine keeps next to it."""
    names = (database.name + suffix for suffix in ("", "-wal", ".wal"))
    return [part for name in names if (part := database.with_name(name)).exists()]


def _digest(path: str | Path) -> str:
    file = Path(path)
    return hashlib.sha256(file.read_bytes()).hexdigest() if file.exists() else "missing"


def _read_database(db: sqlite3.Connection) -> _Database:
    db.row_factory = sqlite3.Row
    tables = [
        row["name"]
        for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        if row["name"] not in _OPERATION_RECORDS
    ]
    marker = db.execute("SELECT operation_nonce FROM restore_markers").fetchone()
    outcome = db.execute(
        "SELECT action FROM audit_logs WHERE action LIKE 'restore.%'"
        " ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return _Database(
        rows=frozenset(
            f"{table}#{index} {row}"
            for table in tables
            for index, row in enumerate(
                sorted(map(_comparable, db.execute(f'SELECT * FROM "{table}"')))
            )
        ),
        keys=tuple(row["path"] for row in db.execute("SELECT path FROM files")),
        claims=tuple(
            row["operation_id"]
            for row in db.execute(
                "SELECT operation_id FROM capacity_reservations"
                " WHERE operation_id LIKE 'restore:%'"
            )
        ),
        marker=marker["operation_nonce"] if marker else None,
        outcome=outcome["action"] if outcome else None,
        ways_in=_ways_in(db),
    )


def _ways_in(db: sqlite3.Connection) -> frozenset[str]:
    return frozenset(
        name for name, query in _WAYS_IN.items() if db.execute(query).fetchone()
    )


def _comparable(row: sqlite3.Row) -> str:
    return repr({column: _settled(column, row[column]) for column in row.keys()})


def _settled(column: str, value: object) -> object:
    """A restore draws the session generation at random; only leaving zero counts."""
    if column == "auth_version":
        return value != 0
    return value is not None if column in _STAMPS else value


class Past(StrEnum):
    """What the archive holds against what the vault holds when it is restored."""

    BLOBS_LOST = "blobs-lost"
    BLOBS_KEPT = "blobs-kept"
    EMPTY = "empty"


def a_vault_with_a_past(
    env: BackupEnv,
    past: Past,
    *,
    first_start: Callable[[BackupEnv], object] | None = None,
) -> RestorableVault:
    """Back up one library, then let the vault move on to a different one.

    ``BLOBS_LOST`` has an archived artifact missing from storage and another still
    there, so the restore creates one and adopts the other. ``BLOBS_KEPT`` only
    adopts, and its archive has no telemetry although the vault does. ``EMPTY``
    restores an archive from before the first model, with telemetry off.

    In all of them somebody was signed in when the backup was made, and their API
    key was revoked afterwards.

    ``first_start`` runs on the empty vault, for a test whose next start is a whole
    application: its first one creates configuration that is not the restore's.
    """
    analytics = env.root / ANALYTICS
    _overlay["data_root"] = env.root
    if past is not Past.EMPTY:
        _overlay["analytics_url"] = SecretStr(f"duckdb:///{analytics.name}")
    command.stamp(_alembic_config(f"sqlite:///{env.db_file}"), "head")
    if first_start is not None:
        with env.new_session() as session:
            get_or_create(session).storage_identity = settings.storage_identity
            session.commit()
        first_start(env)
    with env.new_session() as session:
        printer = build_printer(session)
        assert printer.id is not None
        printer_id = printer.id
        key = _sign_in(session)
        lost = None
        if past is not Past.EMPTY:
            archived = a_stored_gcode_artifact(session, "Archived", content=b"G28\n")
            a_stored_gcode_artifact(session, "Kept", content=b"G1 X1\n")
            build_print_job(session, archived, printer=printer)
            _connect_a_meter(session, printer_id)
            lost = archived
        if past is Past.BLOBS_LOST:
            _sample(analytics, printer_id, _SAMPLED)
        with closing(sqlite3.connect(env.db_file)) as db:
            queued = set() if past is Past.EMPTY else {"queued print"}
            assert _ways_in(db) == {"session", "refresh token", "API key"} | queued
        backup_id = creation.create_backup().id
        key.revoked_at = utcnow()
        session.add(key)
        session.commit()
        if lost is not None:
            _forget(session, lost, erase=past is Past.BLOBS_LOST)
        live = a_stored_gcode_artifact(session, "Live", content=b"G92 E0\n")
        build_print_job(session, live, printer=printer, state=PrintJobState.COMPLETED)
    if past is not Past.EMPTY:
        _sample(analytics, printer_id, _SAMPLED + timedelta(hours=1))
    return RestorableVault(env, analytics, backup_id)


def _sign_in(session: Session) -> ApiKey:
    """Give an account a session and an API key. Returns the key."""
    user = build_user(session, password_hash="unused")
    assert user.id is not None
    key = ApiKey(user_id=user.id, key_hash="a" * 64, prefix="ps_archived")
    session.add(key)
    session.add(
        RefreshToken(
            user_id=user.id,
            token_hash="b" * 64,
            expires_at=utcnow() + timedelta(days=30),
        )
    )
    session.commit()
    return key


def _connect_a_meter(session: Session, printer_id: int) -> None:
    binding_id = Meter(session, printer_id).bind()
    connection = session.exec(select(EnergyConnection)).one()
    connection.health = EnergyHealth.CONNECTED
    assert connection.id is not None
    session.add(connection)
    session.add(
        EnergyWork(
            connection_id=connection.id, connection_version=1, binding_id=binding_id
        )
    )
    session.commit()


def _forget(session: Session, artifact: File, *, erase: bool) -> None:
    session.exec(delete(PrintJob).where(col(PrintJob.file_id) == artifact.id))
    path, model_id = Path(artifact.path), artifact.model_id
    session.delete(artifact)
    session.flush()
    session.exec(delete(Model).where(col(Model.id) == model_id))
    session.commit()
    if erase:
        path.unlink()


def _sample(analytics: Path, printer_id: int, at: datetime) -> None:
    append_duckdb(
        analytics,
        [from_snapshot(printer_id, at, None, None)],
        None,
        interval=TelemetryInterval.SECONDS_5,
        at=at,
    )
