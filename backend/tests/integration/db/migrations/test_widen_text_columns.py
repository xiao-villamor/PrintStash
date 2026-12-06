"""Widening the external text columns on both supported databases (#633).

The revision changes only column types. On SQLite that rebuilds each table,
which drops its triggers, so the migration saves and reinstalls them; on
PostgreSQL the columns are altered in place. Either way every row survives
and the widened columns take the values PostgreSQL refused before.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "a85d448c5c8d"
REVISION = "6905ce63d7db"


def _triggers(engine: Engine) -> set[str]:
    query = (
        "SELECT name FROM sqlite_master WHERE type = 'trigger'"
        if engine.dialect.name == "sqlite"
        else "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal"
    )
    with engine.connect() as connection:
        return set(connection.execute(text(query)).scalars())


@pytest.fixture(
    params=[
        pytest.param("sqlite", id="sqlite"),
        pytest.param("postgresql", id="postgres", marks=pytest.mark.postgres),
    ]
)
def previous(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[str]:
    url = (
        fresh_postgres_database("widen_text")
        if request.param == "postgresql"
        else f"sqlite:///{tmp_path / 'widen-text.sqlite'}"
    )
    if request.param == "postgresql":
        # The historical baseline creates the files/models FK cycle in an
        # order PostgreSQL rejects: install fresh, then step back one revision.
        run_migrations(url)
        command.downgrade(_alembic_config(url), PREVIOUS)
    else:
        command.upgrade(_alembic_config(url), PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    try:
        with engine.begin() as connection:
            seed_schema_row(
                connection, "collections", name="Pack", slug="pack", path="pack"
            )
            seed_schema_row(connection, "tags", name="Resin", slug="resin")
    finally:
        engine.dispose()
    yield url


@pytest.fixture
def engine(previous: str) -> Iterator[Engine]:
    engine = create_engine(normalize_database_url(previous))
    try:
        yield engine
    finally:
        engine.dispose()


class TestWidenTextColumns:
    def test_upgrade_keeps_every_row(self, previous: str, engine: Engine) -> None:
        command.upgrade(_alembic_config(previous), REVISION)

        with engine.connect() as connection:
            rows = connection.execute(
                text("SELECT (SELECT path FROM collections), (SELECT slug FROM tags)")
            ).one()
        assert tuple(rows) == ("pack", "resin")

    def test_upgrade_keeps_every_trigger(self, previous: str, engine: Engine) -> None:
        before = _triggers(engine)

        command.upgrade(_alembic_config(previous), REVISION)

        assert _triggers(engine) == before

    def test_upgraded_schema_takes_a_full_folder_name(
        self, previous: str, engine: Engine
    ) -> None:
        command.upgrade(_alembic_config(previous), REVISION)

        with engine.begin() as connection:
            seed_schema_row(
                connection,
                "collections",
                name="n" * 255,
                slug="long",
                path="/".join(["p" * 127] * 16),
            )
            stored = connection.execute(
                text("SELECT length(name) FROM collections WHERE slug = 'long'")
            ).scalar_one()
        assert stored == 255

    def test_downgrade_keeps_every_trigger(self, previous: str, engine: Engine) -> None:
        command.upgrade(_alembic_config(previous), REVISION)
        before = _triggers(engine)

        command.downgrade(_alembic_config(previous), PREVIOUS)

        assert _triggers(engine) == before


class TestOfflineRendering:
    def test_renders_the_postgres_upgrade_for_review(self) -> None:
        from io import StringIO

        output = StringIO()
        config = _alembic_config("postgresql+psycopg://unused/unused")
        config.output_buffer = output

        command.upgrade(config, f"{PREVIOUS}:{REVISION}", sql=True)

        assert "pg_get_triggerdef" in output.getvalue()
