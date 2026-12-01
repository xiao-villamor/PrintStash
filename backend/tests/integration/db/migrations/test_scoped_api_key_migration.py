"""API key migration preserves legacy integrations without widening restricted keys on rollback."""

from datetime import datetime
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlmodel import Session

from alembic import command
from app.db.models import ApiKeyAccess
from app.modules.identity.auth import authenticate_api_key, create_api_key
from tests.factories import build_user
from tests.factories.migration_rows import seed_schema_row
from tests.paths import ALEMBIC_DIR, ALEMBIC_INI

PARENT = "e8c55e26a9b8"
REVISION = "43560bddc4ed"


@pytest.fixture
def previous_database(tmp_path: Path):
    url = f"sqlite:///{tmp_path / 'api-keys.sqlite'}"
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(ALEMBIC_DIR))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, PARENT)
    engine = create_engine(url)
    try:
        yield config, engine
    finally:
        engine.dispose()


class TestScopedApiKeyMigration:
    def test_upgrades_a_legacy_key_as_full_account(self, previous_database):
        from hashlib import sha256

        config, engine = previous_database
        with Session(engine) as session:
            user = build_user(session, "legacy-key-owner")
            user_id = user.id
        secret = "psk_test-migration-fixture"
        with engine.begin() as connection:
            seed_schema_row(
                connection,
                "api_keys",
                user_id=user_id,
                name="Legacy integration",
                key_hash=sha256(secret.encode()).hexdigest(),
                prefix=secret[:12],
                created_at=datetime(2026, 1, 1),
            )

        command.upgrade(config, REVISION)

        with Session(engine) as session:
            assert authenticate_api_key(session, "legacy-key-owner", secret) is not None

    def test_downgrade_revokes_restricted_keys(self, previous_database):
        config, engine = previous_database
        command.upgrade(config, REVISION)
        with Session(engine) as session:
            user = build_user(session, "scoped-key-owner")
            assert user.id is not None
            record, _ = create_api_key(
                session, user.id, "Assistant", access=ApiKeyAccess.LIBRARY_WRITE
            )
            key_id = record.id

        command.downgrade(config, PARENT)

        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT revoked_at FROM api_keys WHERE id = :id"),
                    {"id": key_id},
                ).scalar_one()
                is not None
            )
