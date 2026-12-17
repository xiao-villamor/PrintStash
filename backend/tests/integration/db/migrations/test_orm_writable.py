"""Seeding an older schema through the current ORM factories.

Migration tests build history with today's factories at an older revision.
``orm_writable`` lends the old tables the columns today's models map, and
takes them back before the migration under test runs.
"""

from sqlalchemy import create_engine, inspect
from sqlmodel import Session

from alembic import command
from app.db.migrate import _alembic_config
from tests.factories import build_file, build_model
from tests.factories.migration_rows import orm_writable

# Before files.canonical_3mf_requested_at existed.
_BEFORE_CANONICAL_3MF = "0de006785c54"


class TestOrmWritable:
    def test_lets_current_factories_write_an_older_schema(self, tmp_path):
        url = f"sqlite:///{tmp_path / 'vault.db'}"
        command.upgrade(_alembic_config(url), _BEFORE_CANONICAL_3MF)
        engine = create_engine(url)
        try:
            with orm_writable(engine), Session(engine) as session:
                artifact = build_file(session, build_model(session))

            assert artifact.id is not None
        finally:
            engine.dispose()

    def test_returns_the_older_schema_unchanged(self, tmp_path):
        url = f"sqlite:///{tmp_path / 'vault.db'}"
        command.upgrade(_alembic_config(url), _BEFORE_CANONICAL_3MF)
        engine = create_engine(url)
        try:
            before = {c["name"] for c in inspect(engine).get_columns("files")}
            with orm_writable(engine), Session(engine) as session:
                build_file(session, build_model(session))

            after = {c["name"] for c in inspect(engine).get_columns("files")}
            assert after == before
            assert "canonical_3mf_requested_at" not in after
        finally:
            engine.dispose()

    def test_leaves_the_migration_free_to_add_its_column(self, tmp_path):
        url = f"sqlite:///{tmp_path / 'vault.db'}"
        config = _alembic_config(url)
        command.upgrade(config, _BEFORE_CANONICAL_3MF)
        engine = create_engine(url)
        try:
            with orm_writable(engine), Session(engine) as session:
                artifact_id = build_file(session, build_model(session)).id

            command.upgrade(config, "head")

            with engine.connect() as connection:
                assert connection.exec_driver_sql(
                    "SELECT canonical_3mf_requested_at FROM files WHERE id = ?",
                    (artifact_id,),
                ).one() == (None,)
        finally:
            engine.dispose()

    def test_leaves_no_lent_table_behind(self, tmp_path):
        """Today's factories write tables an older revision does not have yet."""
        url = f"sqlite:///{tmp_path / 'vault.db'}"
        command.upgrade(_alembic_config(url), _BEFORE_CANONICAL_3MF)
        engine = create_engine(url)
        try:
            before = set(inspect(engine).get_table_names())
            assert "design_versions" not in before
            with orm_writable(engine), Session(engine) as session:
                build_file(session, build_model(session))
            assert set(inspect(engine).get_table_names()) == before
        finally:
            engine.dispose()
