"""Upgrading to read-only library sources keeps what each source did before.

A mounted source enrolled by an earlier release (it has a ``root_identity``)
wrote new revisions into its folder; it keeps write-back on. One that was
never enrolled was blocked; it becomes an ordinary read-only source. Remote
sources stay read-only.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database

PREVIOUS = "6905ce63d7db"
REVISION = "1ac19b35c10a"
TOKEN = "a" * 64

_INSERT = text(
    "INSERT INTO external_libraries (id, edit_version, edit_identity, name, "
    "root_path, source_kind, source_prefix, writeback_enabled, root_identity, "
    "enabled, scan_interval_minutes, scan_schedule, watch_mode, collection_mode, "
    "created_at, updated_at) VALUES (:id, 1, :identity, :name, :root, :kind, '', "
    ":writeback, :token, :enabled, 60, '', 'AUTO', 'MIRROR', "
    "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
)


@pytest.fixture(
    params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
)
def upgraded(request, tmp_path):
    url = (
        fresh_postgres_database("read_only_sources")
        if request.param == "postgresql"
        else f"sqlite:///{tmp_path / 'read-only-sources.sqlite'}"
    )
    config = _alembic_config(url)
    if request.param == "postgresql":
        run_migrations(url)
        command.downgrade(config, PREVIOUS)
    else:
        command.upgrade(config, PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    try:
        with engine.begin() as connection:
            for row in (
                {"id": 1, "name": "enrolled", "kind": "MOUNTED", "token": TOKEN},
                {"id": 2, "name": "legacy", "kind": "MOUNTED", "token": None},
                {"id": 3, "name": "bucket", "kind": "S3", "token": None},
            ):
                connection.execute(
                    _INSERT,
                    {
                        **row,
                        "identity": f"{row['id']:032d}",
                        "root": f"/sources/{row['name']}",
                        "writeback": False,
                        "enabled": True,
                    },
                )
        command.upgrade(config, REVISION)
        with engine.connect() as connection:
            yield {
                name: bool(enabled)
                for name, enabled in connection.execute(
                    text("SELECT name, writeback_enabled FROM external_libraries")
                ).all()
            }
    finally:
        engine.dispose()


class TestReadOnlyLibrarySourcesMigration:
    def test_an_enrolled_mounted_source_keeps_writeback(self, upgraded) -> None:
        assert upgraded["enrolled"] is True

    def test_an_unenrolled_mounted_source_becomes_read_only(self, upgraded) -> None:
        assert upgraded["legacy"] is False

    def test_a_remote_source_stays_read_only(self, upgraded) -> None:
        assert upgraded["bucket"] is False
