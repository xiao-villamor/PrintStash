"""Existing guides keep their content and edit tracking across the visibility upgrade."""

from sqlalchemy import text
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config
from tests.factories.migration_rows import seed_schema_row


class TestDocumentVisibility:
    def test_upgrades_a_collection_guide(self, sqlite_at_revision) -> None:
        url = sqlite_at_revision("29de5b183089")
        engine = create_engine(url)
        try:
            with engine.begin() as connection:
                seed_schema_row(
                    connection, "collections", id=2, name="Kit", slug="kit", path="kit"
                )
                seed_schema_row(
                    connection,
                    "documents",
                    id=7,
                    collection_id=2,
                    kind="MARKDOWN",
                    name="Guide",
                    body="Keep me",
                    edit_version=3,
                )
            config = _alembic_config(url)
            command.upgrade(config, "4f9503ec83d7")
            with engine.begin() as connection:
                assert connection.execute(
                    text(
                        "SELECT collection_id, body, model_visibility FROM documents WHERE id=7"
                    )
                ).one() == (2, "Keep me", "direct")
                connection.execute(
                    text("UPDATE documents SET name='Manual' WHERE id=7")
                )
                assert (
                    connection.scalar(
                        text("SELECT edit_version FROM documents WHERE id=7")
                    )
                    == 4
                )
            command.downgrade(config, "29de5b183089")
            with engine.begin() as connection:
                assert (
                    connection.scalar(text("SELECT body FROM documents WHERE id=7"))
                    == "Keep me"
                )
        finally:
            engine.dispose()
