"""Items captured before grouping existed keep importing separate Models.

The new column decides what an import creates, so an upgrade must not change it for a
capture that is already waiting, and deleting a Multipart Model must leave the item
that made it readable.
"""

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from tests.factories.migration_rows import seed_schema_row
from tests.paths import ALEMBIC_DIR, ALEMBIC_INI

BEFORE = "82c78db3f98d"
AFTER = "ae93c337b8fa"


@pytest.fixture
def config(tmp_path) -> Config:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(ALEMBIC_DIR))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path / 'group.sqlite'}")
    command.upgrade(config, BEFORE)
    return config


@pytest.fixture
def engine(config: Config):
    engine = create_engine(config.get_main_option("sqlalchemy.url") or "")
    with engine.begin() as connection:
        seed_schema_row(connection, "users", id=5, username="printer")
        seed_schema_row(
            connection,
            "inbox_items",
            id=22,
            owner_user_id=5,
            source_kind="BROWSER",
            state="REVIEW",
            source_url="https://files.example.com/box.zip",
        )
    yield engine
    engine.dispose()


class TestCaptureGroupingMigration:
    def test_keeps_a_waiting_capture_separate(self, config: Config, engine) -> None:
        command.upgrade(config, AFTER)

        with engine.connect() as connection:
            assert connection.execute(
                text(
                    "SELECT grouping, resulting_multipart_model_id, source_url"
                    " FROM inbox_items WHERE id = 22"
                )
            ).one() == ("separate", None, "https://files.example.com/box.zip")

    @pytest.mark.parametrize("grouping", ["separate", "multipart", "parts"])
    def test_stores_each_grouping(self, config: Config, engine, grouping: str) -> None:
        command.upgrade(config, AFTER)

        with engine.begin() as connection:
            connection.execute(
                text("UPDATE inbox_items SET grouping = :grouping"),
                {"grouping": grouping},
            )
            assert (
                connection.execute(text("SELECT grouping FROM inbox_items")).scalar()
                == grouping
            )

    def test_refuses_an_unknown_grouping(self, config: Config, engine) -> None:
        command.upgrade(config, AFTER)

        with engine.connect() as connection, pytest.raises(IntegrityError):
            connection.execute(text("UPDATE inbox_items SET grouping = 'everything'"))

    def test_forgets_a_deleted_multipart_model(self, config: Config, engine) -> None:
        command.upgrade(config, AFTER)

        with engine.begin() as connection:
            connection.execute(text("PRAGMA foreign_keys = ON"))
            seed_schema_row(connection, "multipart_models", id=7, slug="box")
            connection.execute(
                text("UPDATE inbox_items SET resulting_multipart_model_id = 7")
            )
            connection.execute(text("DELETE FROM multipart_models WHERE id = 7"))
            assert connection.execute(
                text("SELECT id, resulting_multipart_model_id FROM inbox_items")
            ).one() == (22, None)

    def test_downgrade_keeps_the_capture(self, config: Config, engine) -> None:
        command.upgrade(config, AFTER)
        command.downgrade(config, BEFORE)

        with engine.connect() as connection:
            row = connection.execute(text("SELECT * FROM inbox_items")).mappings().one()
        assert row["id"] == 22
        assert not {"grouping", "resulting_multipart_model_id"} & set(row)
