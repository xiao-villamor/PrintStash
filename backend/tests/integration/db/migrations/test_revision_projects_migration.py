"""Revisions uploaded before keep their data and simply have no project."""

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import File, RevisionProject
from tests.containers import fresh_postgres_database
from tests.factories.analytics import build_statistics_vault
from tests.factories.migration_rows import orm_writable

_PREVIOUS = "e0f3b2430790"
_REVISION = "f0efd55ee459"
_NAME_INDEX = "ix_files_original_filename"


@pytest.fixture(
    params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
)
def previous_vault(request, tmp_path):
    """Alembic configuration, engine and file names of a vault before the change."""
    url = (
        f"sqlite:///{tmp_path / 'vault.db'}"
        if request.param == "sqlite"
        else fresh_postgres_database("revision_projects")
    )
    config = _alembic_config(url)
    if request.param == "postgresql":
        run_migrations(url)
        command.downgrade(config, _PREVIOUS)
    else:
        command.upgrade(config, _PREVIOUS)
    engine = create_engine(url)
    with orm_writable(engine, seed_printers=True), Session(engine) as session:
        build_statistics_vault(session)
        names = session.exec(
            select(File.id, File.original_filename).order_by(File.id)
        ).all()
    yield config, engine, names
    engine.dispose()


def _indexes(engine) -> set[str | None]:
    return {index["name"] for index in inspect(engine).get_indexes("files")}


class TestUpgrade:
    def test_keeps_every_file_without_a_project(self, previous_vault) -> None:
        config, engine, names = previous_vault

        command.upgrade(config, _REVISION)

        with Session(engine) as session:
            kept = select(File.id, File.original_filename).order_by(File.id)
            assert session.exec(kept).all() == names
            assert session.exec(select(RevisionProject)).all() == []

    def test_finds_files_by_name_through_an_index(self, previous_vault) -> None:
        config, engine, _ = previous_vault

        command.upgrade(config, _REVISION)

        assert _NAME_INDEX in _indexes(engine)

    def test_refuses_an_empty_project(self, previous_vault) -> None:
        config, engine, names = previous_vault
        command.upgrade(config, _REVISION)

        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO revision_projects"
                    " (file_id, filename, size_bytes, sha256, created_at)"
                    " VALUES (:file, 'a.3mf', 0, 'a', CURRENT_TIMESTAMP)"
                ),
                {"file": names[0][0]},
            )


class TestDowngrade:
    def test_returns_to_the_previous_schema(self, previous_vault) -> None:
        config, engine, names = previous_vault
        command.upgrade(config, _REVISION)

        command.downgrade(config, _PREVIOUS)

        assert "revision_projects" not in inspect(engine).get_table_names()
        assert _NAME_INDEX not in _indexes(engine)
        with Session(engine) as session:
            kept = select(File.id, File.original_filename).order_by(File.id)
            assert session.exec(kept).all() == names
