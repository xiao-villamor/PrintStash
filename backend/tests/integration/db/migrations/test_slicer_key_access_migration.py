"""The slicer printing level rebuilds the key table and never widens a key."""

from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlmodel import Session

from alembic import command
from app.db.models import ApiKeyAccess
from app.modules.identity.auth import create_api_key
from tests.factories import build_user
from tests.paths import ALEMBIC_DIR, ALEMBIC_INI

BEFORE = "af7786d70197"
AFTER = "abe3b1e0eac2"


@pytest.fixture
def migrated(tmp_path: Path):
    url = f"sqlite:///{tmp_path / 'slicer-key.sqlite'}"
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(ALEMBIC_DIR))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, BEFORE)
    engine = create_engine(url)
    try:
        yield config, engine
    finally:
        engine.dispose()


def _add_key(engine, access: ApiKeyAccess) -> int:
    with Session(engine) as session:
        user = build_user(session, f"owner-{access}")
        assert user.id is not None
        record, _ = create_api_key(session, user.id, "Slicer", access=access)
        assert record.id is not None
        return record.id


def _access(engine) -> dict[int, tuple[str, bool]]:
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT id, access, revoked_at FROM api_keys"))
        return {row.id: (row.access, row.revoked_at is not None) for row in rows}


class TestSlicerKeyAccessMigration:
    def test_upgrade_keeps_existing_keys_beside_the_new_level(self, migrated) -> None:
        config, engine = migrated
        account = _add_key(engine, ApiKeyAccess.ACCOUNT)

        command.upgrade(config, AFTER)

        slicer = _add_key(engine, ApiKeyAccess.SLICER_PRINT)
        assert _access(engine) == {
            account: ("account", False),
            slicer: ("slicer_print", False),
        }

    def test_downgrade_leaves_a_slicer_key_uploads_only(self, migrated) -> None:
        config, engine = migrated
        command.upgrade(config, AFTER)
        account = _add_key(engine, ApiKeyAccess.ACCOUNT)
        slicer = _add_key(engine, ApiKeyAccess.SLICER_PRINT)

        command.downgrade(config, BEFORE)

        assert _access(engine) == {
            account: ("account", False),
            slicer: ("library_upload", False),
        }
