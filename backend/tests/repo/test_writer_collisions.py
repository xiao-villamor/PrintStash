"""The suite notices application code that would lock itself out of SQLite.

Each case runs a small call compiled under ``app/``, because only application
frames count. The in-memory database here accepts every one of these writes,
which is why the suite needs the recorder at all.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any
from weakref import ref

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

from tests import _writer_collisions
from tests._writer_collisions import COLLISIONS, KNOWN_DEFECTS, WriterCollision

_SOURCE = """
def write(connection):
    connection.execute(INSERT)

def nested(first, second):
    write(first)
    write(second)

def committed(first, second):
    write(first)
    first.commit()
    write(second)

def rolled_back(first, second):
    write(first)
    first.rollback()
    write(second)

def same_connection(first, second):
    write(first)
    write(first)

def read_second(first, second):
    write(first)
    second.execute(SELECT)

def through(first, second, stand_in):
    write(first)
    stand_in(second)

def with_local(first, second, local):
    kept = local()
    write(first)

def raw(first, second, statement):
    first.exec_driver_sql(statement)
    write(second)
"""


@pytest.fixture
def probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Keep simulated application frames outside the measured source tree."""
    app_root = tmp_path / "app"
    monkeypatch.setattr(_writer_collisions, "_APP", f"{app_root}/")
    module = app_root / "collision_probe.py"
    names: dict[str, Any] = {
        "INSERT": text("INSERT INTO notes VALUES (1)"),
        "SELECT": text("SELECT * FROM notes"),
    }
    exec(compile(_SOURCE, str(module), "exec"), names)  # noqa: S102
    return names


@pytest.fixture
def database() -> Callable[[], Engine]:
    def make() -> Engine:
        engine = create_engine("sqlite://", poolclass=StaticPool)
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE notes (id INTEGER)")
        return engine

    return make


@pytest.fixture
def run(database):
    """Run a call on two connections, refusing a collision between them."""

    def run(call: Callable[..., None], *extra: object, engines=None) -> None:
        first_engine, second_engine = engines or [database()] * 2
        with (
            COLLISIONS.refused(),
            first_engine.connect() as first,
            second_engine.connect() as second,
        ):
            call(first, second, *extra)

    return run


class TestWriterCollisions:
    def test_guards_every_test(self, request: pytest.FixtureRequest) -> None:
        assert "_refuse_writer_collisions" in request.fixturenames

    def test_names_both_writes_of_a_call_that_locks_itself_out(
        self, probe, run
    ) -> None:
        with pytest.raises(WriterCollision) as refused:
            run(probe["nested"])

        message = str(refused.value)
        assert "app/collision_probe.py:6 nested" in message
        assert "app/collision_probe.py:7 nested" in message
        assert "Commit the first write before the second starts" in message

    @pytest.mark.parametrize(
        "statement",
        [
            "BEGIN IMMEDIATE",
            "CREATE TABLE labels (id INTEGER)",
            "WITH one AS (SELECT 1) INSERT INTO notes SELECT * FROM one",
        ],
    )
    def test_reports_a_write_lock_taken_by_raw_sql(
        self, probe, run, statement: str
    ) -> None:
        with pytest.raises(WriterCollision, match="on two SQLite connections"):
            run(partial(probe["raw"], statement=statement))

    def test_accepts_raw_sql_that_only_reads(self, probe, run) -> None:
        reading = "WITH one AS (SELECT 1) SELECT * FROM one"

        run(partial(probe["raw"], statement=reading))

    def test_reports_a_call_that_continues_an_open_transaction(
        self, probe, run
    ) -> None:
        def consecutive_calls(first, second) -> None:
            probe["write"](first)
            probe["nested"](first, second)

        with pytest.raises(WriterCollision, match="collision_probe.py:6 nested"):
            run(consecutive_calls)

    @pytest.mark.parametrize(
        "call", ["committed", "rolled_back", "same_connection", "read_second"]
    )
    def test_accepts_a_call_that_never_waits_for_itself(
        self, probe, run, call: str
    ) -> None:
        run(probe[call])

    def test_accepts_writes_to_two_databases(self, probe, run, database) -> None:
        run(probe["nested"], engines=(database(), database()))

    def test_accepts_a_transaction_the_test_left_open(self, probe, run) -> None:
        def separate_calls(first, second) -> None:
            probe["write"](first)
            probe["write"](second)

        run(separate_calls)

    def test_accepts_a_concurrent_writer_a_test_stands_in_for(self, probe, run) -> None:
        run(probe["through"], lambda second: probe["write"](second))

    def test_lets_go_of_the_local_variables_of_a_finished_call(
        self, probe, run
    ) -> None:
        class Local:
            pass

        made: list[ref[Local]] = []

        def local() -> Local:
            value = Local()
            made.append(ref(value))
            return value

        def uncommitted_call(first, second) -> None:
            probe["with_local"](first, second, local)
            assert made[0]() is None

        run(uncommitted_call)

    def test_leaves_out_a_known_defect(self, probe, run, monkeypatch) -> None:
        monkeypatch.setitem(KNOWN_DEFECTS, "collision_probe.py:nested", "example")

        run(probe["nested"])
