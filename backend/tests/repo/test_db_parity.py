"""The suite's database enforces what production's does.

A test database that is easier than the real one is worse than no test database: it
turns a class of production failure into a class the suite cannot express. That is
not hypothetical here. `PRAGMA foreign_keys` was off for the whole session — the
teardown wiped tables inside a transaction, where SQLite silently ignores the pragma
that was meant to restore it — and the suite therefore went green on a delete path
that returns 500 on a real installation.

Nothing asserted the pragma, so nothing noticed. This file is that assertion, and it
runs in every lane.

`foreign_keys=ON` specifically, because `app/db/session.py` sets it on every
connection and the schema leans on it: soft-delete columns, the ownership ledger and
the staging leases all encode "this row cannot outlive that one" as a constraint
rather than as code.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel

from app.db.session import _set_sqlite_pragmas

# Every pragma the app installs per connection that a test could plausibly depend
# on, with the value production runs. `journal_mode` is deliberately absent: an
# in-memory database cannot use WAL, and pinning it here would assert something
# about the test engine rather than about parity.
PRODUCTION_PRAGMAS = {"foreign_keys": 1}


def _row_counts(engine: Engine) -> dict[str, int]:
    with engine.connect() as connection:
        return {
            table: connection.exec_driver_sql(
                f"SELECT count(*) FROM {table}"
            ).scalar_one()
            for table in SQLModel.metadata.tables
        }


class TestTestDatabase:
    @pytest.mark.parametrize("quantization", ["float32", "int8", "binary"])
    def test_reset_removes_registered_native_index_tables(
        self, db_session, monkeypatch, quantization
    ) -> None:
        from printstash_core.inference.transforms import IndexTransform
        from sqlalchemy import inspect

        from app.core.config import _overlay
        from app.modules.search import vector_index
        from tests.conftest import _truncate_all
        from tests.factories import build_embedding_space, build_index_generation

        monkeypatch.setitem(_overlay, "search_native_vectors_enabled", True)
        generation = build_index_generation(
            db_session,
            build_embedding_space(db_session, native_dimension=8),
            index_backend="sqlite_vec",
            index_dimension=8,
            quantization=quantization,
            transform_json=IndexTransform.approved(8, 8, quantization).metadata(),
        )
        assert vector_index.prepare(db_session, generation)
        name = generation.vector_table_name
        db_session.commit()
        engine = db_session.get_bind()
        db_session.close()

        _truncate_all(engine)

        assert not any(
            table.startswith(name) for table in inspect(engine).get_table_names()
        )

    def test_reset_leaves_what_a_new_database_holds(self, db_session: Session) -> None:
        """Deleting a print writes to the outbox of the analytics projection."""
        from tests.conftest import _init_test_db, _truncate_all
        from tests.factories import build_file, build_model, build_print_job

        build_print_job(db_session, build_file(db_session, build_model(db_session)))
        db_session.commit()
        used = db_session.get_bind()
        db_session.close()
        new = create_engine("sqlite://", poolclass=StaticPool)
        event.listen(new, "connect", _set_sqlite_pragmas)
        _init_test_db(new)

        _truncate_all(used)
        _truncate_all(new)

        assert _row_counts(used) == _row_counts(new)

    def test_reset_deletes_only_from_tables_with_rows(
        self, db_session: Session, sql_statements
    ) -> None:
        from tests.conftest import _truncate_all

        engine = db_session.get_bind()
        db_session.close()
        used = {table for table, rows in _row_counts(engine).items() if rows}

        with sql_statements.recording() as log:
            _truncate_all(engine)

        emptied = {
            statement.sql.removeprefix("DELETE FROM ")
            for statement in log.statements
            if statement.sql.startswith("DELETE FROM ")
        }
        assert emptied == used

    @pytest.mark.parametrize("pragma", sorted(PRODUCTION_PRAGMAS))
    def test_matches_the_pragma_production_runs(
        self, db_session: Session, pragma: str
    ) -> None:
        expected = PRODUCTION_PRAGMAS[pragma]

        actual = db_session.exec(text(f"PRAGMA {pragma}")).one()[0]

        assert actual == expected, (
            f"the test database runs PRAGMA {pragma}={actual}, production runs "
            f"{expected}. A constraint production enforces and the suite does not is "
            "a bug the suite cannot fail on — see tests/conftest.py::_truncate_all."
        )

    def test_a_dangling_foreign_key_is_refused(self, db_session: Session) -> None:
        # The pragma reading 1 is not proof it is being applied: it is per-connection,
        # and `db_session` is not necessarily on the connection that was checked
        # above. This asserts the behaviour instead of the setting.
        from sqlalchemy.exc import IntegrityError

        from app.db.models import Collection

        db_session.add(Collection(name="orphan", slug="orphan", created_by=987654))

        with pytest.raises(IntegrityError):
            db_session.commit()
        db_session.rollback()


class TestColumnLengths:
    """SQLite stores any string in a VARCHAR(n); PostgreSQL refuses (#633).

    `tests/_column_lengths.py` makes every SQLite engine in the run refuse the
    write PostgreSQL would, whichever way the statement was built.
    """

    @staticmethod
    def _insert_core(session: Session, name: str) -> None:
        from sqlalchemy import insert

        from app.db.models import Collection

        session.execute(insert(Collection).values(name=name, slug="s", path="p"))

    @staticmethod
    def _insert_orm(session: Session, name: str) -> None:
        from app.db.models import Collection

        session.add(Collection(name=name, slug="s", path="p"))
        session.flush()

    @staticmethod
    def _insert_many(session: Session, name: str) -> None:
        from sqlalchemy import insert

        from app.db.models import Collection

        session.execute(
            insert(Collection),
            [
                {"name": "ok", "slug": "a", "path": "a"},
                {"name": name, "slug": "b", "path": "b"},
            ],
        )

    @staticmethod
    def _update(session: Session, name: str) -> None:
        from sqlalchemy import update

        from app.db.models import Collection

        session.add(Collection(name="ok", slug="u", path="u"))
        session.flush()
        session.execute(
            update(Collection).where(Collection.path == "u").values(name=name)
        )

    @pytest.mark.parametrize(
        "write",
        ["_insert_core", "_insert_orm", "_insert_many", "_update"],
        ids=["core-insert", "orm-flush", "executemany", "update"],
    )
    def test_refuses_a_value_longer_than_its_column(
        self, db_session: Session, write: str
    ) -> None:
        from tests._column_lengths import ColumnLengthExceeded

        with pytest.raises(ColumnLengthExceeded, match="collections.name"):
            getattr(self, write)(db_session, "x" * 256)

    def test_accepts_a_value_at_the_column_length(self, db_session: Session) -> None:
        from app.db.models import Collection

        db_session.add(Collection(name="x" * 255, slug="s", path="p"))
        db_session.flush()

    def test_accepts_excess_that_is_only_trailing_spaces(
        self, db_session: Session
    ) -> None:
        # PostgreSQL truncates trailing spaces instead of raising.
        from app.db.models import Collection

        db_session.add(Collection(name="x" * 255 + "   ", slug="s", path="p"))
        db_session.flush()

    def test_lets_a_where_clause_compare_a_longer_literal(
        self, db_session: Session
    ) -> None:
        from sqlmodel import select

        from app.db.models import Collection

        found = db_session.exec(
            select(Collection).where(Collection.path == "y" * 5000)
        ).all()

        assert found == []
