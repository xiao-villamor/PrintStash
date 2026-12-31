"""Storing the assistant access choice keeps the configuration's triggers.

One trigger advances ``vault_edit_version`` on every change. A rebuilt table
loses it on SQLite, and two editors could then overwrite each other.
"""

from pathlib import Path

import pytest
from sqlalchemy import text
from sqlmodel import Session, create_engine

from alembic import command
from app.db.migrate import _alembic_config
from tests.factories import build_system_config

PREVIOUS = "ae93c337b8fa"
REVISION = "ca99aa40df4c"


@pytest.fixture
def vault_url(tmp_path: Path) -> str:
    url = f"sqlite:///{tmp_path / 'mcp-access.sqlite'}"
    command.upgrade(_alembic_config(url), REVISION)
    engine = create_engine(url)
    try:
        with Session(engine) as session:
            build_system_config(session, currency="EUR")
            session.commit()
    finally:
        engine.dispose()
    return url


def _edit_advances_the_version(url: str) -> bool:
    engine = create_engine(url)
    read = text("SELECT vault_edit_version FROM system_config WHERE id=1")
    try:
        with engine.begin() as connection:
            before = connection.execute(read).scalar_one()
            connection.execute(text("UPDATE system_config SET currency='GBP'"))
            return connection.execute(read).scalar_one() == before + 1
    finally:
        engine.dispose()


class TestMcpAccessMigration:
    def test_upgrade_keeps_the_edit_version_trigger(self, vault_url: str) -> None:
        assert _edit_advances_the_version(vault_url)

    def test_downgrade_keeps_the_edit_version_trigger(self, vault_url: str) -> None:
        command.downgrade(_alembic_config(vault_url), PREVIOUS)

        assert _edit_advances_the_version(vault_url)
