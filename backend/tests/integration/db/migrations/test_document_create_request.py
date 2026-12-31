"""Documents survive the migration that lets one remember the request that made it."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from alembic import command
from app.db.models import Document
from tests.factories import build_document
from tests.factories.migration_rows import orm_writable
from tests.paths import ALEMBIC_DIR, ALEMBIC_INI

PARENT = "fc3344e20ff0"
REVISION = "82c78db3f98d"


@pytest.fixture
def migrated_database(tmp_path: Path) -> Iterator[tuple[Config, Engine]]:
    url = f"sqlite:///{tmp_path / 'documents.sqlite'}"
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(ALEMBIC_DIR))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, REVISION)
    engine = create_engine(url)
    try:
        yield config, engine
    finally:
        engine.dispose()


def _triggers(engine: Engine) -> dict[str, str]:
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'")
        )
        return {row.name: row.sql for row in rows}


class TestDocumentCreateRequestMigration:
    def test_keeps_documents_without_a_request(
        self, migrated_database: tuple[Config, Engine]
    ) -> None:
        config, engine = migrated_database
        with orm_writable(engine), Session(engine) as session:
            document_id = build_document(session, "Legacy guide", body="Glue it").id

        command.downgrade(config, PARENT)
        command.upgrade(config, REVISION)

        with orm_writable(engine), Session(engine) as session:
            document = session.get_one(Document, document_id)
            assert (document.name, document.body) == ("Legacy guide", "Glue it")
            assert document.create_request_key is None
            assert document.create_request_fingerprint is None

    def test_a_downgrade_keeps_every_trigger(
        self, migrated_database: tuple[Config, Engine]
    ) -> None:
        config, engine = migrated_database
        before = _triggers(engine)
        assert any("documents" in sql for sql in before.values())

        command.downgrade(config, PARENT)

        assert _triggers(engine) == before

    def test_two_documents_cannot_share_a_request(
        self, migrated_database: tuple[Config, Engine]
    ) -> None:
        _, engine = migrated_database
        with orm_writable(engine), Session(engine) as session:
            build_document(session, create_request_key="a" * 64)

            with pytest.raises(IntegrityError):
                build_document(session, create_request_key="a" * 64)
