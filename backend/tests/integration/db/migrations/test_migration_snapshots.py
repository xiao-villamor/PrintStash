"""Reusing an Alembic prefix must leave each SQLite upgrade independent."""

from sqlalchemy import create_engine

from alembic import command
from app.db.migrate import _alembic_config

BEFORE = "a1c7e4f9b23d"
AFTER = "b2d8f6a1c94e"


def _revision(url: str) -> str:
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return connection.exec_driver_sql(
                "SELECT version_num FROM alembic_version"
            ).scalar_one()
    finally:
        engine.dispose()


class TestMigrationSnapshots:
    def test_upgrading_one_copy_leaves_the_next_at_its_parent(self, sqlite_at_revision):
        first = sqlite_at_revision(BEFORE)
        command.upgrade(_alembic_config(first), AFTER)

        second = sqlite_at_revision(BEFORE)

        assert _revision(first) == AFTER
        assert _revision(second) == BEFORE

    def test_each_revision_has_its_own_snapshot(self, sqlite_at_revision):
        assert _revision(sqlite_at_revision(BEFORE)) == BEFORE
        assert _revision(sqlite_at_revision(AFTER)) == AFTER
