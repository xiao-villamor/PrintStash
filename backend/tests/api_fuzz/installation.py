"""A disposable vault that a campaign changes and puts back.

The database is a file with the production connection pragmas, so each session
has its own connection as it does in production. What a request changed is read
by comparing the files, the rows and the process state with the pristine copy.
"""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from app.core.config import _overlay
from app.db.session import (
    SQLiteSessionFactory,
    _set_sqlite_pragmas,
    get_session_factory,
    override_session_factory,
)
from app.modules.administration import runtime_config
from app.runtime import maintenance
from tests._env import use_local_storage
from tests.api_fuzz.rows import Identity, build_rows


@dataclass(frozen=True)
class RowChange:
    """One row a request wrote; ``before`` or ``after`` is absent."""

    table: str
    before: dict[str, Any] | None
    after: dict[str, Any] | None


@dataclass(frozen=True)
class Changes:
    rows: tuple[RowChange, ...] = ()
    files: tuple[str, ...] = ()
    process: tuple[str, ...] = ()
    stranded_collections: tuple[int, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.rows or self.files or self.process)

    def __str__(self) -> str:
        tables = sorted({change.table for change in self.rows})
        return f"tables {tables}, files {list(self.files)}, {list(self.process)}"


class Installation:
    """The vault, its identities, and its pristine copy."""

    def __init__(
        self,
        database: Path,
        factory: SQLiteSessionFactory,
        roots: tuple[Path, ...],
        identities: dict[str, Identity],
    ) -> None:
        self.factory = factory
        self.identities = identities
        self._database = database
        self._roots = roots
        self._pristine = database.with_name("pristine.sqlite")
        self._kept = database.with_name("kept")
        self._kept.mkdir()
        with sqlite3.connect(database) as connection:
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.close()
        shutil.copyfile(database, self._pristine)
        self._overlay = dict(_overlay)
        self._files: dict[Path, Path] = {}
        for number, path in enumerate(self._present_files()):
            self._files[path] = self._kept / str(number)
            shutil.copyfile(path, self._files[path])
        self._stamps = {path: _stamp(path) for path in self._files}
        self._directories = [p for r in roots for p in r.rglob("*") if p.is_dir()]
        self._connection = self._open_beside_pristine()
        self._tables = {
            name: [
                row["name"]
                for row in self._connection.execute(f'PRAGMA table_info("{name}")')
                if row["pk"]
            ]
            for (name,) in self._connection.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table'"
            ).fetchall()
        }
        self._written_tables = _written_tables_query(self._tables)
        self._written: tuple[str, ...] = ()
        self._version = self._data_version()
        self._disturbed = False

    def _open_beside_pristine(self) -> sqlite3.Connection:
        """A connection of our own, whose writes fire no trigger."""
        connection = sqlite3.connect(
            self._database, isolation_level=None, check_same_thread=False
        )
        connection.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA synchronous=OFF")
        connection.execute("ATTACH ? AS pristine", (str(self._pristine),))
        return connection

    def _data_version(self) -> int:
        """A number that moves when another connection writes."""
        return self._connection.execute("PRAGMA main.data_version").fetchone()[0]

    def close(self) -> None:
        self._connection.close()

    def _present_files(self) -> list[Path]:
        return sorted(p for r in self._roots for p in r.rglob("*") if p.is_file())

    def changes(self) -> Changes:
        """What differs from the pristine vault."""
        process = []
        if maintenance.restore_in_progress():
            process.append("maintenance holds every write")
        if _overlay != self._overlay:
            process.append("settings")
        rows = tuple(self._row_changes())
        touched = any(change.table == "collections" for change in rows)
        files = tuple(self._file_changes())
        self._disturbed = bool(files)
        return Changes(
            rows=rows,
            files=files,
            process=tuple(process),
            stranded_collections=self._stranded_collections() if touched else (),
        )

    def _stranded_collections(self) -> tuple[int, ...]:
        return tuple(
            row[0]
            for row in self._connection.execute(
                "SELECT child.id FROM collections AS child"
                " JOIN collections AS parent ON parent.id = child.parent_id"
                " WHERE child.deleted_at IS NULL AND parent.deleted_at IS NOT NULL"
            )
        )

    def _file_changes(self) -> Iterator[str]:
        present = set(self._present_files())
        for path in sorted(present | self._files.keys()):
            if path not in present or _stamp(path) != self._stamps.get(path):
                yield str(path.relative_to(self._database.parent))

    def _row_changes(self) -> Iterator[RowChange]:
        if self._data_version() != self._version:
            rows = self._connection.execute(self._written_tables).fetchall()
            self._written = tuple(name for (name,) in rows)
            self._version = self._data_version()
        for table in self._written:
            yield from _table_changes(self._connection, table, self._tables[table])

    def restore(self) -> None:
        """Return the vault and the process to their pristine state."""
        maintenance.reset_for_tests()
        if _overlay != self._overlay:
            _overlay.clear()
            _overlay.update(self._overlay)
        for _ in self._row_changes():
            pass
        if self._written:
            self._restore_rows()
        if self._disturbed:
            self._restore_files()

    def _restore_rows(self) -> None:
        self._connection.execute("BEGIN IMMEDIATE")
        for table in self._written:
            self._connection.execute(f'DELETE FROM main."{table}"')
            self._connection.execute(
                f'INSERT INTO main."{table}" SELECT * FROM pristine."{table}"'
            )
        self._connection.execute("COMMIT")
        self._written = ()

    def _restore_files(self) -> None:
        for directory in self._directories:
            directory.mkdir(parents=True, exist_ok=True)
        for path in self._present_files():
            if path not in self._files:
                path.unlink()
        for path, kept in self._files.items():
            if not path.exists() or _stamp(path) != self._stamps[path]:
                shutil.copyfile(kept, path)
                self._stamps[path] = _stamp(path)
        self._disturbed = False


def _without_disk_flushes(connection: sqlite3.Connection, _record: object) -> None:
    """Skip fsync: it guards against power loss, which ends a campaign anyway."""
    connection.execute("PRAGMA synchronous=OFF").close()


def _stamp(path: Path) -> tuple[int, int, int]:
    status = path.stat()
    return status.st_mtime_ns, status.st_size, status.st_ino


def _written_tables_query(tables: Iterable[str]) -> str:
    def missing(first: str, second: str, table: str) -> str:
        return (
            f'EXISTS (SELECT * FROM {first}."{table}"'
            f' EXCEPT SELECT * FROM {second}."{table}")'
        )

    return " UNION ALL ".join(
        f"SELECT '{table}' WHERE {missing('main', 'pristine', table)}"
        f" OR {missing('pristine', 'main', table)}"
        for table in tables
    )


def _table_changes(
    connection: sqlite3.Connection, table: str, keys: list[str]
) -> Iterator[RowChange]:
    def only_in(first: str, second: str) -> list[dict[str, Any]]:
        rows = connection.execute(
            f'SELECT * FROM {first}."{table}" EXCEPT SELECT * FROM {second}."{table}"'
        )
        return [dict(row) for row in rows]

    def by_key(rows: list[dict[str, Any]]) -> dict[tuple[Any, ...], dict[str, Any]]:
        return {tuple(row[key] for key in keys or row): row for row in rows}

    before = by_key(only_in("pristine", "main"))
    after = by_key(only_in("main", "pristine"))
    for key in [*before, *(key for key in after if key not in before)]:
        yield RowChange(table, before.get(key), after.get(key))


@contextmanager
def installed(folder: Path) -> Iterator[Installation]:
    """Build a vault in *folder* and bind the application to it."""
    database = folder / "vault.sqlite"
    previous = get_session_factory()
    engine = create_engine(
        f"sqlite:///{database}",
        connect_args={"check_same_thread": False},
    )
    event.listen(engine, "connect", _set_sqlite_pragmas)
    event.listen(engine, "connect", _without_disk_flushes)
    SQLModel.metadata.create_all(engine)
    factory = SQLiteSessionFactory(engine)
    override_session_factory(factory)
    _overlay["db_url"] = f"sqlite:///{database}"
    _overlay["backup_dir"] = folder / "backups"
    (folder / "backups").mkdir()
    use_local_storage(folder)
    try:
        with Session(engine) as session:
            identities = build_rows(session, folder)
            runtime_config.ensure_storage_identity(session)
        roots = tuple(
            folder / name
            for name in (
                "files",
                "thumbs",
                "staging",
                "backups",
                "library-0",
                "library-1",
            )
        )
        with closing(Installation(database, factory, roots, identities)) as vault:
            yield vault
    finally:
        override_session_factory(previous)
        engine.dispose()
        maintenance.reset_for_tests()
