"""Snapshots leave nothing behind, and PostgreSQL uses the same portable archive.

A database in WAL mode grows two companion files while a connection is open. A
validation that waited for garbage collection to close its connection left them
in the temporary directory after every verification.
"""

import gc
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, make_url, text
from sqlmodel import Session, SQLModel

from alembic import command
from app.core.config import _overlay
from app.db.migrate import _alembic_config
from app.db.session import (
    SQLiteSessionFactory,
    get_session_factory,
    override_session_factory,
)
from app.db.url import normalize_database_url
from app.modules.backups.backup import snapshot
from tests.containers import postgres_url
from tests.factories import (
    build_embedding_space,
    build_file,
    build_index_generation,
    build_model,
    build_passage_vector,
)


def _wal_database(path: Path) -> Path:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE vault (note TEXT)")
        connection.executemany("INSERT INTO vault VALUES (?)", [("x" * 500,)] * 200)
    return path


@pytest.fixture
def without_garbage_collection() -> Iterator[None]:
    gc.disable()
    yield
    gc.enable()


@pytest.mark.usefixtures("without_garbage_collection")
class TestSnapshotValidation:
    def test_successive_validations_leave_no_companion_files(self, tmp_path: Path):
        for index in range(3):
            snapshot._validate_sqlite_snapshot(_wal_database(tmp_path / f"{index}.db"))

        assert sorted(path.name for path in tmp_path.iterdir()) == [
            "0.db",
            "1.db",
            "2.db",
        ]

    def test_a_damaged_database_leaves_no_companion_files(self, tmp_path: Path):
        database = _wal_database(tmp_path / "damaged.db")
        content = bytearray(database.read_bytes())
        content[4096 * 3 : 4096 * 6] = bytes(4096 * 3)
        database.write_bytes(content)

        with pytest.raises((sqlite3.DatabaseError, RuntimeError)):
            snapshot._validate_sqlite_snapshot(database)

        assert [path.name for path in tmp_path.iterdir()] == ["damaged.db"]

    def test_another_open_database_keeps_its_companion_files(self, tmp_path: Path):
        live = _wal_database(tmp_path / "live.db")
        with closing(sqlite3.connect(live)) as connection, connection:
            connection.execute("INSERT INTO vault VALUES ('pending')")
            connection.commit()

            snapshot._validate_sqlite_snapshot(_wal_database(tmp_path / "copy.db"))

            assert {path.name for path in tmp_path.iterdir()} == {
                "copy.db",
                "live.db",
                "live.db-shm",
                "live.db-wal",
            }


@pytest.fixture
def postgres_backup(backup_env, monkeypatch):
    root = make_url(normalize_database_url(postgres_url()))
    base = create_engine(root)
    schema = "backup_" + uuid4().hex
    with base.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    url = root.update_query_dict({"options": f"-csearch_path={schema}"})
    engine = create_engine(url)
    SQLModel.metadata.create_all(engine)
    config = _alembic_config(url.render_as_string(hide_password=False))
    command.stamp(config, "head")
    previous = get_session_factory()
    monkeypatch.setitem(_overlay, "db_url", url.render_as_string(hide_password=False))
    override_session_factory(SQLiteSessionFactory(engine))
    try:
        yield engine
    finally:
        override_session_factory(previous)
        engine.dispose()
        with base.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        base.dispose()


@pytest.mark.postgres
class TestPostgresSnapshot:
    def test_restores_native_floats_from_portable_backup(self, postgres_backup):
        engine = postgres_backup
        with Session(engine) as session:
            model = build_model(session, "Preserved")
            file = build_file(session, model)
            model.thumbnail_file_id = file.id
            session.add(model)
            session.commit()
            space = build_embedding_space(session)
            generation = build_index_generation(session, space)
            vector = build_passage_vector(session, generation, file)
            identity, blob = vector.id, vector.vector_blob
        with snapshot._sqlite_snapshot_file() as path:
            # Snapshot is portable SQLite, not a pgvector-dependent SQL dump.
            portable = create_engine(f"sqlite:///{path}")
            try:
                with portable.connect() as connection:
                    assert (
                        connection.execute(
                            text("SELECT vector_blob FROM passage_vectors")
                        ).scalar_one()
                        == blob
                    )
            finally:
                portable.dispose()
            with engine.begin() as connection:
                connection.execute(text("UPDATE models SET name='Changed'"))
                connection.execute(text("DELETE FROM passage_vectors"))
            snapshot._restore_database_from_path(path)
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT name FROM models")).scalar_one()
                == "Preserved"
            )
            assert connection.execute(
                text("SELECT id,vector_blob FROM passage_vectors")
            ).one() == (identity, blob)
        assert snapshot.database_backup_capability().restore_supported
        assert snapshot._database_snapshot_size() > 0
