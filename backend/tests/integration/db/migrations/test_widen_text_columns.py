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


class TestStoredLongSlugs:
    """SQLite stored collection slugs longer than their column; PostgreSQL never did.

    A path lookup now slugs a folder name to its bounded form, so the upgrade
    rewrites each over-long slug, and every path below it, to that form. The
    next scan of a remote library then finds the folder instead of creating
    a duplicate beside it.
    """

    NAME = "Dragon Hunters of the Shattered Isles Complete Release " * 3

    @pytest.fixture
    def legacy(self, tmp_path: Path) -> Iterator[Engine]:
        from app.modules.storage.storage import slugify

        url = f"sqlite:///{tmp_path / 'legacy-slugs.sqlite'}"
        command.upgrade(_alembic_config(url), PREVIOUS)
        engine = create_engine(normalize_database_url(url))
        slug = slugify(self.NAME)
        with engine.begin() as connection:
            # Raw driver SQL: this is the state only SQLite could hold.
            connection.exec_driver_sql(
                "INSERT INTO collections (id, name, slug, path, created_at) "
                "VALUES (1, ?, ?, ?, '2026-01-01'), (2, 'Kid', 'kid', ?, '2026-01-01')",
                (self.NAME, slug, slug, f"{slug}/kid"),
            )
            connection.exec_driver_sql(
                "UPDATE collections SET parent_id = 1 WHERE id = 2"
            )
            connection.exec_driver_sql(
                "INSERT INTO collections (id, name, slug, path, created_at) "
                "VALUES (3, 'Short', 'short', 'short', '2026-01-01')"
            )
        try:
            yield engine
        finally:
            engine.dispose()

    def test_lookups_find_the_upgraded_folder(self, legacy: Engine) -> None:
        from app.modules.library.taxonomy import collection_slug

        command.upgrade(_alembic_config(str(legacy.url)), REVISION)

        with legacy.connect() as connection:
            path = connection.execute(
                text("SELECT path FROM collections WHERE id = 2")
            ).scalar_one()
        # The Library addresses a folder by its slugs, which the app bounds the
        # same way as the migration.
        assert path == "/".join(collection_slug(part) for part in (self.NAME, "Kid"))

    def test_leaves_folders_with_fitting_slugs_alone(self, legacy: Engine) -> None:
        command.upgrade(_alembic_config(str(legacy.url)), REVISION)

        with legacy.connect() as connection:
            row = connection.execute(
                text("SELECT slug, path FROM collections WHERE id = 3")
            ).one()
        assert tuple(row) == ("short", "short")
