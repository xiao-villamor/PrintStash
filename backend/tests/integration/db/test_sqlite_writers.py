"""Only new local writers should wait before SQLite enforces its own WAL lock."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy import Column, Integer, MetaData, Table, create_engine, event, select
from sqlalchemy.exc import OperationalError

from app.db.session import _set_sqlite_pragmas
from app.db.sqlite_writers import coordinate_sqlite_writers

# A scratch table exercises the driver without involving any product entity.
_values = Table("probe", MetaData(), Column("n", Integer, primary_key=True))


@pytest.fixture
def database(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'writers.sqlite'}")
    event.listen(engine, "connect", _set_sqlite_pragmas)
    try:
        _values.create(engine)
        yield engine
    finally:
        engine.dispose()


class TestCoordinateSqliteWriters:
    @pytest.mark.parametrize(
        ("statement", "finish", "expected"),
        [
            (None, "commit", [1]),
            (_values.insert().values(n=2), "rollback", [2]),
            (_values.update().values(n=3), "commit", [3]),
            (_values.delete(), "commit", []),
        ],
    )
    def test_writer_waits_before_entering_sqlite(
        self, database, statement, finish, expected
    ):
        requested, at_driver = Event(), Event()

        @event.listens_for(database, "before_cursor_execute")
        def observe_request(conn, *_):
            if conn.info.get("waiting"):
                requested.set()

        coordinate_sqlite_writers(database, 30_000)

        @event.listens_for(database, "before_cursor_execute")
        def observe_dispatch(conn, *_):
            if conn.info.get("waiting"):
                at_driver.set()

        def contend():
            with database.begin() as writer:
                writer.info["waiting"] = True
                try:
                    if statement is None:
                        writer.exec_driver_sql("BEGIN IMMEDIATE")
                    else:
                        writer.execute(statement)
                finally:
                    writer.info.pop("waiting")

        with ThreadPoolExecutor(1) as pool, database.connect() as owner:
            if statement is not None:
                owner.exec_driver_sql("BEGIN IMMEDIATE")
            owner.execute(_values.insert().values(n=1))
            with database.connect() as reader:
                assert reader.execute(select(_values.c.n)).all() == []
            future = pool.submit(contend)
            assert requested.wait(5)
            assert not at_driver.wait(0.02)
            if finish == "commit":
                owner.commit()
            else:
                owner.rollback()
            future.result(timeout=5)
            assert at_driver.is_set()

        with database.connect() as reader:
            assert reader.scalars(select(_values.c.n)).all() == expected

    def test_retries_after_an_external_writer_releases_the_lock(self, database):
        coordinate_sqlite_writers(database, 30_000)
        other = create_engine(database.url)
        try:
            with other.connect() as external, database.connect() as local:
                external.exec_driver_sql("BEGIN IMMEDIATE")
                local.exec_driver_sql("PRAGMA busy_timeout=1")
                with pytest.raises(OperationalError, match="database is locked"):
                    local.exec_driver_sql("BEGIN IMMEDIATE")
                local.rollback()
                external.rollback()
                local.exec_driver_sql("BEGIN IMMEDIATE")
                local.execute(_values.insert().values(n=1))
                local.commit()
                assert external.scalar(select(_values.c.n)) == 1
        finally:
            other.dispose()

    def test_lost_connection_discards_uncommitted_work(self, database):
        coordinate_sqlite_writers(database, 30_000)
        with database.connect() as owner:
            owner.execute(_values.insert().values(n=1))
            owner.invalidate()
            with database.begin() as replacement:
                replacement.execute(_values.insert().values(n=1))
        with database.connect() as reader:
            assert reader.scalars(select(_values.c.n)).all() == [1]

    def test_existing_transaction_keeps_its_snapshot(self, database):
        coordinate_sqlite_writers(database, 30_000)
        with database.connect() as snapshot:
            snapshot.exec_driver_sql("BEGIN")
            assert snapshot.scalar(select(_values.c.n)) is None
            with database.begin() as writer:
                writer.execute(_values.insert().values(n=1))
            assert snapshot.scalar(select(_values.c.n)) is None
            with pytest.raises(OperationalError, match="database is locked"):
                snapshot.execute(_values.delete())
            snapshot.rollback()
            assert snapshot.scalar(select(_values.c.n)) == 1

    def test_autocommit_is_not_grouped(self, database):
        coordinate_sqlite_writers(database, 30_000)
        with database.connect() as writer, database.connect() as reader:
            writer.execution_options(isolation_level="AUTOCOMMIT")
            writer.execute(_values.insert().values(n=1))
            assert reader.scalar(select(_values.c.n)) == 1
            writer.rollback()
            assert reader.scalar(select(_values.c.n)) == 1
