"""Upgrading an existing library keeps accounts intact and makes photos optional."""

from sqlalchemy import inspect, text
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config
from tests.factories.migration_rows import seed_schema_row


class TestUserAvatarsMigration:
    def test_photo_upgrade_preserves_existing_account(self, sqlite_at_revision) -> None:
        url = sqlite_at_revision("94c0ea53752d")
        engine = create_engine(url)
        try:
            with engine.begin() as connection:
                seed_schema_row(connection, "users", id=7, username="member")
            config = _alembic_config(url)
            command.upgrade(config, "29de5b183089")
            with engine.begin() as connection:
                assert connection.scalar(text("SELECT count(*) FROM user_avatars")) == 0
                connection.execute(
                    text(
                        "INSERT INTO user_avatars (user_id, version, webp) VALUES (7, 'a', :image)"
                    ),
                    {"image": b"photo"},
                )
            command.downgrade(config, "94c0ea53752d")
            assert not inspect(engine).has_table("user_avatars")
            with engine.connect() as connection:
                assert (
                    connection.scalar(text("SELECT username FROM users WHERE id=7"))
                    == "member"
                )
        finally:
            engine.dispose()
