"""An upgraded install gets back the triggers three table rebuilds dropped.

SQLite drops a table's triggers when a migration rebuilds it. Without them an
edit to a printer or library source no longer advances its edit version, so
two editors overwrite each other without a conflict, and a printer change no
longer advances the browse revision that tells open lists to reload.
"""

from pathlib import Path

import pytest
from sqlalchemy import Connection, text
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config

PREVIOUS = "ebe25f8e5a95"
REVISION = "547392441a3c"


@pytest.fixture
def upgraded_url(tmp_path: Path) -> str:
    url = f"sqlite:///{tmp_path / 'lost-triggers.sqlite'}"
    command.upgrade(_alembic_config(url), PREVIOUS)
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text("""
                INSERT INTO printers (
                    id, name, moonraker_url, status, provider, created_at, updated_at
                ) VALUES (
                    1, 'Voron', 'http://voron.local', 'offline', 'moonraker',
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
            """)
            )
            connection.execute(
                text("""
                INSERT INTO external_libraries (
                    id, name, root_path, enabled, scan_interval_minutes,
                    collection_mode, scan_schedule, watch_mode, source_kind,
                    source_prefix, writeback_enabled, edit_identity,
                    created_at, updated_at
                ) VALUES (
                    1, 'NAS', '/library', true, 60, 'mirror', '', 'auto',
                    'mounted', '', false, 'identity-1',
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
            """)
            )
    finally:
        engine.dispose()
    command.upgrade(_alembic_config(url), REVISION)
    return url


def _advances(connection: Connection, read: str, write: str) -> bool:
    before = connection.execute(text(read)).scalar_one()
    connection.execute(text(write))
    # The printer edit trigger's own UPDATE fires the browse trigger again, so
    # the browse revision can advance twice for one edit, as on a fresh install.
    return connection.execute(text(read)).scalar_one() > before


class TestRestoreLostTriggers:
    @pytest.mark.parametrize(
        ("read", "write"),
        [
            pytest.param(
                "SELECT edit_version FROM printers WHERE id = 1",
                "UPDATE printers SET name = 'Voron 2.4' WHERE id = 1",
                id="printer-edit-version",
            ),
            pytest.param(
                "SELECT edit_version FROM external_libraries WHERE id = 1",
                "UPDATE external_libraries SET name = 'Archive' WHERE id = 1",
                id="source-edit-version",
            ),
            pytest.param(
                "SELECT revision FROM library_revision WHERE id = 1",
                "UPDATE printers SET name = 'Voron 2.4' WHERE id = 1",
                id="printer-browse-revision",
            ),
        ],
    )
    def test_an_edit_advances_its_version_after_the_upgrade(
        self, upgraded_url: str, read: str, write: str
    ) -> None:
        engine = create_engine(upgraded_url)
        try:
            with engine.begin() as connection:
                assert _advances(connection, read, write)
        finally:
            engine.dispose()
