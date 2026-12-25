"""Upgrading to listed source archives changes no existing source (#635).

Every source configured before the upgrade keeps leaving its archives out
until an administrator switches listing on, and the database refuses an
archive mode outside the enum. The downgrade drops the listing again.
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

PREVIOUS = "eab8f402ac94"
REVISION = "0de006785c54"

_INSERT = text(
    "INSERT INTO external_libraries (id, edit_version, edit_identity, name, "
    "root_path, source_kind, source_prefix, writeback_enabled, enabled, "
    "scan_interval_minutes, scan_schedule, watch_mode, collection_mode, "
    "created_at, updated_at) VALUES (1, 1, :identity, 'nas', '/sources/nas', "
    "'MOUNTED', '', false, true, 60, '', 'AUTO', 'MIRROR', "
    "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
)


@pytest.fixture(
    params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
)
def database(request, tmp_path):
    url = (
        fresh_postgres_database("source_archives")
        if request.param == "postgresql"
        else f"sqlite:///{tmp_path / 'source-archives.sqlite'}"
    )
    config = _alembic_config(url)
    if request.param == "postgresql":
        run_migrations(url)
        command.downgrade(config, PREVIOUS)
    else:
        command.upgrade(config, PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    with engine.begin() as connection:
        connection.execute(_INSERT, {"identity": "0" * 32})
    command.upgrade(config, REVISION)
    try:
        yield engine, config
    finally:
        engine.dispose()


class TestSourceArchivesMigration:
    def test_an_existing_source_ignores_archives(self, database) -> None:
        engine, _ = database

        with engine.connect() as connection:
            mode = connection.execute(
                text("SELECT archive_mode FROM external_libraries")
            ).scalar_one()

        assert mode == "ignore"

    def test_refuses_an_unknown_archive_mode(self, database) -> None:
        engine, _ = database

        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(
                text("UPDATE external_libraries SET archive_mode = 'extract'")
            )

    def test_downgrade_drops_the_listing(self, database) -> None:
        engine, config = database

        command.downgrade(config, PREVIOUS)

        assert "source_archives" not in inspect(engine).get_table_names()
