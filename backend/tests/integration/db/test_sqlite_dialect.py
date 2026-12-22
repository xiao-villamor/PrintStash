"""A write scoped by a common table expression, on the engines the app creates.

It starts with WITH, which ``sqlite3`` does not take for a write. It must still
report how many rows it changed and be undone by a rollback, or a caller that
checks the count refuses an operation that was in fact saved.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, delete, func, insert, literal, update
from sqlalchemy import select as sa_select
from sqlmodel import Session, SQLModel, col, create_engine, select

from app.db.models import Tag
from tests.factories import build_tag


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    engine = create_engine(f"sqlite:///{tmp_path / 'scoped.sqlite'}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        for name in ("one", "two", "three"):
            build_tag(session, name)
    yield engine
    engine.dispose()


def _named(*names: str):
    scope = select(Tag.id).where(col(Tag.name).in_(names)).cte("scope")
    return col(Tag.id).in_(select(scope.c.id))


def _names(engine: Engine) -> list[str]:
    with Session(engine) as session:
        return list(session.exec(select(Tag.name).order_by(Tag.name)).all())


WRITES = [
    pytest.param(
        lambda: update(Tag).where(_named("one", "two")).values(slug=Tag.slug + "-x"),
        2,
        id="update",
    ),
    pytest.param(lambda: delete(Tag).where(_named("one")), 1, id="delete"),
    pytest.param(lambda: delete(Tag).where(_named("absent")), 0, id="no-match"),
]


class TestScopedWrite:
    @pytest.mark.parametrize(("write", "rows"), WRITES)
    def test_reports_the_rows_it_changed(self, engine: Engine, write, rows) -> None:
        with Session(engine) as session:
            assert session.connection().execute(write()).rowcount == rows

    def test_is_undone_by_a_rollback(self, engine: Engine) -> None:
        with Session(engine) as session:
            session.execute(delete(Tag).where(_named("one", "two")))
            session.rollback()

        assert _names(engine) == ["one", "three", "two"]

    def test_is_kept_by_a_commit(self, engine: Engine) -> None:
        with Session(engine) as session:
            session.execute(delete(Tag).where(_named("one", "two")))
            session.commit()

        assert _names(engine) == ["three"]

    def test_an_insert_is_undone_by_a_rollback(self, engine: Engine) -> None:
        scope = select(Tag.name).where(Tag.name == "one").cte("scope")
        copied = sa_select(
            scope.c.name + literal("-copy"), literal("copy"), func.current_timestamp()
        )
        with Session(engine) as session:
            result = session.connection().execute(
                insert(Tag).from_select(["name", "slug", "created_at"], copied)
            )
            assert result.rowcount == 1
            session.rollback()

        assert _names(engine) == ["one", "three", "two"]

    def test_joins_the_transaction_of_its_caller(self, engine: Engine) -> None:
        with Session(engine) as session:
            session.get_one(Tag, 3).name = "renamed"
            session.flush()
            session.execute(delete(Tag).where(_named("one")))
            session.rollback()

        assert _names(engine) == ["one", "three", "two"]
