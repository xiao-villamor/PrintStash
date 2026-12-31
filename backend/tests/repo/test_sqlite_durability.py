"""A test's SQLite file skips the disk, and nothing else about it changes.

The level is a speed-up for databases that die with their test. It must not reach
a connection the application configured, or a test would run the application with
a setting no installation has.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DatabaseError

from app.core.config import _overlay
from app.db.session import _set_sqlite_pragmas

OFF, NORMAL, FULL = 0, 1, 2


def _level(engine: Engine) -> int:
    with engine.connect() as connection:
        return connection.exec_driver_sql("PRAGMA synchronous").scalar_one()


@pytest.fixture
def engine_for(tmp_path: Path) -> Iterator[Callable[..., Engine]]:
    engines: list[Engine] = []

    def build(name: str = "vault.sqlite", **options: object) -> Engine:
        engines.append(create_engine(f"sqlite:///{tmp_path / name}", **options))
        return engines[-1]

    yield build
    for engine in engines:
        engine.dispose()


class TestSqliteDurability:
    def test_an_unconfigured_connection_skips_the_disk(self, engine_for):
        assert _level(engine_for()) == OFF

    @pytest.mark.parametrize(("setting", "level"), [("NORMAL", NORMAL), ("FULL", FULL)])
    def test_the_application_keeps_the_level_it_chose(
        self, engine_for, monkeypatch, setting, level
    ):
        monkeypatch.setitem(_overlay, "sqlite_synchronous", setting)
        engine = engine_for()
        event.listen(engine, "connect", _set_sqlite_pragmas)

        assert _level(engine) == level

    def test_a_connection_opened_with_a_level_keeps_it(self, engine_for, tmp_path):
        def configured() -> sqlite3.Connection:
            connection = sqlite3.connect(tmp_path / "vault.sqlite")
            connection.execute("PRAGMA synchronous=NORMAL")
            return connection

        assert _level(engine_for(creator=configured)) == NORMAL

    def test_an_unreadable_file_fails_at_its_first_statement(
        self, engine_for, tmp_path
    ):
        (tmp_path / "vault.sqlite").write_text("not a database" * 100)

        with engine_for().connect() as connection:
            with pytest.raises(DatabaseError, match="not a database"):
                connection.exec_driver_sql("SELECT name FROM sqlite_master")
