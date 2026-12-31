"""Upgrading to archived-model indexing changes no existing source (#696).

A source that listed archives keeps listing them, and its listed archives
keep their rows, now marked as never indexed. The database accepts the new
``index`` mode and refuses anything else. A downgrade turns an indexing
source back into a listing one and drops the index of archived models.
"""

from __future__ import annotations

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "7f8d53b8fac0"
REVISION = "47ee9196687c"

_INSERT = text(
    "INSERT INTO external_libraries (id, edit_version, edit_identity, name, "
    "root_path, source_kind, source_prefix, writeback_enabled, enabled, "
    "scan_interval_minutes, scan_schedule, watch_mode, collection_mode, "
    "archive_mode, created_at, updated_at) VALUES (1, 1, :identity, 'nas', "
    "'/sources/nas', 'MOUNTED', '', false, true, 60, '', 'AUTO', 'MIRROR', "
    "'list', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
)


@pytest.fixture(
    params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
)
def database(request, tmp_path):
    url = (
        fresh_postgres_database("archived_models")
        if request.param == "postgresql"
        else f"sqlite:///{tmp_path / 'archived-models.sqlite'}"
    )
    run_migrations(url)
    config = _alembic_config(url)
    command.downgrade(config, PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    with engine.begin() as connection:
        connection.execute(_INSERT, {"identity": "0" * 32})
        seed_schema_row(
            connection,
            "source_archives",
            id=1,
            library_id=1,
            source_key="kit.zip",
            name="kit.zip",
            format="zip",
            size_bytes=10,
        )
    command.upgrade(config, REVISION)
    try:
        yield engine, config
    finally:
        engine.dispose()


class TestArchivedModelsMigration:
    def test_a_listing_source_keeps_listing_with_nothing_indexed(
        self, database
    ) -> None:
        engine, _ = database

        with engine.connect() as connection:
            mode = connection.execute(
                text("SELECT archive_mode FROM external_libraries")
            ).scalar_one()
            archive = connection.execute(
                text(
                    "SELECT source_key, indexed_size, indexed_mtime, indexed_etag "
                    "FROM source_archives"
                )
            ).one()

        assert mode == "list"
        assert tuple(archive) == ("kit.zip", None, None, None)

    def test_the_mode_check_admits_index_only(self, database) -> None:
        engine, _ = database

        with engine.begin() as connection:
            connection.execute(
                text("UPDATE external_libraries SET archive_mode = 'index'")
            )
        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(
                text("UPDATE external_libraries SET archive_mode = 'extract'")
            )

    def test_refuses_an_unknown_skip_reason(self, database) -> None:
        engine, _ = database

        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO archive_index_skips (archive_id, path, layer, reason) "
                    "VALUES (1, NULL, 1, 'unknown')"
                )
            )

    def test_downgrade_turns_indexing_into_listing(self, database) -> None:
        engine, config = database
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE external_libraries SET archive_mode = 'index'")
            )

        command.downgrade(config, PREVIOUS)

        with engine.connect() as connection:
            mode = connection.execute(
                text("SELECT archive_mode FROM external_libraries")
            ).scalar_one()
        tables = set(inspect(engine).get_table_names())
        assert mode == "list"
        assert not {"archive_members", "archive_index_skips"} & tables
        assert "source_archives" in tables
        command.upgrade(config, REVISION)
