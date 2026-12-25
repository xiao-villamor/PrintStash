"""Source upgrades preserve indexed children and independent edit versions."""

from io import StringIO

import pytest
from sqlalchemy import text
from sqlmodel import Session, create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import ExternalLibrary
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "46d9d9f875bc"
REVISION = "5291a5f0231c"


@pytest.fixture(
    params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
)
def legacy_source_url(request, tmp_path):
    url = (
        fresh_postgres_database("source_edit_upgrade")
        if request.param == "postgresql"
        else f"sqlite:///{tmp_path / 'source-edit.sqlite'}"
    )
    root_path = str(tmp_path / "source")
    config = _alembic_config(url)
    if request.param == "postgresql":
        run_migrations(url)
        command.downgrade(config, PREVIOUS)
    else:
        command.upgrade(config, PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    try:
        with engine.begin() as connection:
            seed_schema_row(
                connection,
                "external_libraries",
                id=1,
                name="Preserved",
                root_path=root_path,
                source_kind="MOUNTED",
                watch_mode="AUTO",
                collection_mode="MIRROR",
                enabled=True,
                scan_schedule="0 2 * * *",
            )
            seed_schema_row(connection, "models", id=1, name="Linked", slug="linked")
            seed_schema_row(
                connection,
                "files",
                id=1,
                model_id=1,
                original_filename="linked.stl",
                file_type="STL",
                version=1,
                is_external=True,
                external_library_id=1,
            )
    finally:
        engine.dispose()
    return url, root_path, "0 2 * * *"


class TestSourceEditMigration:
    def test_preserves_source_data_through_migration(self, legacy_source_url):
        url, original_config, original_secrets = legacy_source_url
        config = _alembic_config(url)
        command.upgrade(config, REVISION)
        engine = create_engine(normalize_database_url(url))
        try:
            with engine.begin() as connection:
                assert connection.execute(
                    text(
                        "SELECT name,edit_version,length(edit_identity) FROM external_libraries"
                    )
                ).one() == ("Preserved", 1, 32)
                connection.execute(text("UPDATE external_libraries SET enabled=false"))
                assert (
                    connection.execute(
                        text("SELECT edit_version FROM external_libraries")
                    ).scalar_one()
                    == 2
                )
            command.downgrade(config, PREVIOUS)
            # The ORM reads the current table, so read it back at head.
            command.upgrade(config, "head")
            with Session(engine) as session:
                row = session.get(ExternalLibrary, 1)
                assert row is not None
                assert row.root_path == original_config
                assert row.scan_schedule == original_secrets
                assert row.enabled is False
                assert row.edit_version == 1
                source_id = session.execute(
                    text("SELECT external_library_id FROM files WHERE id=1")
                ).scalar_one()
                assert source_id == row.id
        finally:
            engine.dispose()


class TestOfflineSourceEditMigration:
    @pytest.mark.parametrize(
        "url",
        ["sqlite:///offline.sqlite", "postgresql+psycopg://unused/unused"],
        ids=["sqlite", "postgres"],
    )
    def test_renders_the_source_upgrade_offline(self, url):
        output = StringIO()
        config = _alembic_config(url)
        config.output_buffer = output

        command.upgrade(config, f"{PREVIOUS}:{REVISION}", sql=True)

        assert "ADD COLUMN edit_version" in output.getvalue()
        assert "ps_source_external_libraries_edit_v1" in output.getvalue()
