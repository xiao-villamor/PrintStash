"""Collections from an older release can be edited conditionally after upgrading.

The upgrade gives existing rows a starting version and keeps every trigger the
table already had. Losing one on SQLite would silently freeze a counter other
features read. When this goes red, an upgraded vault refuses valid saves or
stops noticing competing ones.
"""

from __future__ import annotations

from io import StringIO
from pathlib import Path

import pytest
from sqlalchemy import Connection, text
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database

PREVIOUS = "b261c83808ab"
REVISION = "cba9002ba2e7"


@pytest.fixture(
    params=[
        pytest.param("sqlite", id="sqlite"),
        pytest.param("postgresql", id="postgres", marks=pytest.mark.postgres),
    ]
)
def older_vault_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "postgresql":
        url = fresh_postgres_database("collection_edit_upgrade")
        run_migrations(url)
        command.downgrade(_alembic_config(url), PREVIOUS)
    else:
        url = f"sqlite:///{tmp_path / 'collections.sqlite'}"
        command.upgrade(_alembic_config(url), PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO collections (id,name,slug,parent_id,path,readme,created_at) VALUES "
                    "(1,'Parts','parts',NULL,'parts','About parts',CURRENT_TIMESTAMP),"
                    "(2,'Brackets','brackets',1,'parts/brackets',NULL,CURRENT_TIMESTAMP)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO tags (id,name,slug,created_at) VALUES (1,'steel','steel',CURRENT_TIMESTAMP)"
                )
            )
    finally:
        engine.dispose()
    return url


def _versions(connection: Connection) -> list[int]:
    return list(
        connection.execute(
            text("SELECT edit_version FROM collections ORDER BY id")
        ).scalars()
    )


class TestCollectionEditMigration:
    def test_starts_existing_collections_at_the_first_version(
        self, older_vault_url: str
    ) -> None:
        command.upgrade(_alembic_config(older_vault_url), REVISION)

        engine = create_engine(normalize_database_url(older_vault_url))
        try:
            with engine.begin() as connection:
                assert _versions(connection) == [1, 1]
                assert connection.execute(
                    text("SELECT name,path,readme FROM collections ORDER BY id")
                ).all() == [
                    ("Parts", "parts", "About parts"),
                    ("Brackets", "parts/brackets", None),
                ]
        finally:
            engine.dispose()

    @pytest.mark.parametrize(
        ("change", "expected"),
        [
            ("UPDATE collections SET readme='Edited' WHERE id=1", [2, 1]),
            (
                'UPDATE collections SET cover_selection=\'{"kind": "models"}\' WHERE id=1',
                [2, 1],
            ),
            (
                "INSERT INTO collection_tags (collection_id,tag_id) VALUES (1,1)",
                [2, 1],
            ),
            ("UPDATE collections SET path='moved/brackets' WHERE id=2", [1, 1]),
        ],
        ids=["description", "cover", "tag", "derived-path"],
    )
    def test_counts_edits_after_the_upgrade(
        self, older_vault_url: str, change: str, expected: list[int]
    ) -> None:
        command.upgrade(_alembic_config(older_vault_url), REVISION)
        engine = create_engine(normalize_database_url(older_vault_url))
        try:
            with engine.begin() as connection:
                connection.execute(text(change))

                assert _versions(connection) == expected
        finally:
            engine.dispose()

    def test_round_trip_keeps_edits(self, older_vault_url: str) -> None:
        config = _alembic_config(older_vault_url)
        command.upgrade(config, REVISION)
        engine = create_engine(normalize_database_url(older_vault_url))
        try:
            with engine.begin() as connection:
                connection.execute(
                    text("UPDATE collections SET readme='Edited' WHERE id=1")
                )

            command.downgrade(config, PREVIOUS)
            command.upgrade(config, REVISION)

            with engine.begin() as connection:
                assert _versions(connection) == [1, 1]
                assert (
                    connection.execute(
                        text("SELECT readme FROM collections WHERE id=1")
                    ).scalar_one()
                    == "Edited"
                )
        finally:
            engine.dispose()

    def test_keeps_the_triggers_the_table_already_had(self, tmp_path: Path) -> None:
        url = f"sqlite:///{tmp_path / 'triggers.sqlite'}"
        config = _alembic_config(url)
        command.upgrade(config, PREVIOUS)
        engine = create_engine(url)
        names = text("SELECT name FROM sqlite_master WHERE type='trigger'")
        try:
            with engine.begin() as connection:
                before = set(connection.execute(names).scalars())

            command.upgrade(config, REVISION)
            with engine.begin() as connection:
                upgraded = set(connection.execute(names).scalars())
            command.downgrade(config, PREVIOUS)

            assert before < upgraded
            with engine.begin() as connection:
                assert set(connection.execute(names).scalars()) == before
        finally:
            engine.dispose()

    @pytest.mark.parametrize(
        "url", ["sqlite:///offline.sqlite", "postgresql+psycopg://unused/unused"]
    )
    def test_renders_without_a_connection(self, url: str) -> None:
        output = StringIO()
        config = _alembic_config(url)
        config.output_buffer = output

        command.upgrade(config, f"{PREVIOUS}:{REVISION}", sql=True)

        assert "ADD COLUMN edit_version" in output.getvalue()
        assert "ps_collection_tags_edit_delete_v1" in output.getvalue()
