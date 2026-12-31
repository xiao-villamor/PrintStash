"""``read_snapshot`` holds one repeatable-read snapshot on PostgreSQL.

Read committed gives every statement its own snapshot, so a browse page built
from several reads during a scan saw a different catalog in each and was
rejected. The block now reads one read-only snapshot, ends it on exit, and
leaves a caller transaction that has written untouched.
"""

from collections.abc import Iterator

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session, create_engine

from app.db.migrate import run_migrations
from app.db.models import Model
from app.db.transactions import read_snapshot
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories import build_model

NAME = text("SELECT name FROM models WHERE id=:id")


@pytest.fixture
def pg_engine() -> Iterator:
    url = fresh_postgres_database("read_snapshot")
    run_migrations(url)
    engine = create_engine(normalize_database_url(url))
    try:
        yield engine
    finally:
        engine.dispose()


def _rename(engine, model_id: int, name: str) -> None:
    with Session(engine) as writer:
        writer.execute(
            text("UPDATE models SET name=:name WHERE id=:id"),
            {"name": name, "id": model_id},
        )
        writer.commit()


class TestReadSnapshot:
    def test_reads_share_one_snapshot(self, pg_engine):
        with Session(pg_engine) as setup:
            model_id = build_model(setup, "Before").id
        with Session(pg_engine) as reader, read_snapshot(reader) as held:
            first = reader.execute(NAME, {"id": model_id}).scalar_one()
            _rename(pg_engine, model_id, "After")
            second = reader.execute(NAME, {"id": model_id}).scalar_one()

        assert held is True
        assert (first, second) == ("Before", "Before")

    def test_ends_a_read_only_caller_transaction_without_expiring_its_objects(
        self, pg_engine
    ):
        with Session(pg_engine) as setup:
            model_id = build_model(setup, "Before").id
        with Session(pg_engine) as reader:
            # Authentication reads the user through the request's session first.
            loaded = reader.get(Model, model_id)
            _rename(pg_engine, model_id, "After")
            with read_snapshot(reader) as held:
                current = reader.execute(NAME, {"id": model_id}).scalar_one()

            assert (held, current) == (True, "After")
            assert "name" in loaded.__dict__
            assert loaded.name == "Before"
            assert reader.in_transaction() is False

    def test_leaves_a_caller_transaction_that_wrote_open(self, pg_engine):
        with Session(pg_engine) as setup:
            model_id = build_model(setup, "Before").id
        with Session(pg_engine) as session:
            session.execute(
                text("UPDATE models SET name='Pending' WHERE id=:id"), {"id": model_id}
            )
            with read_snapshot(session) as held:
                pending = session.execute(NAME, {"id": model_id}).scalar_one()

            assert (held, pending) == (False, "Pending")
            assert session.in_transaction() is True
            session.rollback()
        with Session(pg_engine) as observer:
            assert observer.get(Model, model_id).name == "Before"

    def test_refuses_a_write_inside_the_block(self, pg_engine):
        with Session(pg_engine) as setup:
            model_id = build_model(setup, "Kept").id
        with Session(pg_engine) as session:
            with pytest.raises(DBAPIError, match="read-only transaction"):
                with read_snapshot(session):
                    session.execute(
                        text("UPDATE models SET name='Lost' WHERE id=:id"),
                        {"id": model_id},
                    )
        with Session(pg_engine) as observer:
            assert observer.get(Model, model_id).name == "Kept"
