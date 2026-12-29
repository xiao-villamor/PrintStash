"""Links made before Collections could be shared keep opening their Model.

``share_links`` gains a second kind of target and rebuilds its table on SQLite, so
the rows of an old installation must come through with their token, their options
and their Model, and must not start accepting requests.
"""

from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "39a518949a92"


@pytest.fixture(
    params=[
        pytest.param("sqlite", id="sqlite"),
        pytest.param("postgresql", id="postgres", marks=pytest.mark.postgres),
    ]
)
def upgraded(request, sqlite_at_revision) -> Iterator[Engine]:
    if request.param == "postgresql":
        url = fresh_postgres_database("collection_sharing")
        run_migrations(url)
        command.downgrade(_alembic_config(url), PREVIOUS)
    else:
        url = sqlite_at_revision(PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    try:
        with engine.begin() as conn:
            seed_schema_row(conn, "models", id=1, name="Hook", slug="hook")
            seed_schema_row(
                conn,
                "share_links",
                id=1,
                model_id=1,
                token_hash="a" * 64,
                allow_download=True,
                access_count=3,
            )
        command.upgrade(_alembic_config(url), "head")
        yield engine
    finally:
        engine.dispose()


class TestCollectionSharingMigration:
    def test_keeps_an_old_link_as_it_was(self, upgraded: Engine) -> None:
        with upgraded.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT model_id, collection_id, token_hash, allow_download, "
                    "access_count, include_descendants, allow_requests FROM share_links"
                )
            ).one()
        assert tuple(row) == (1, None, "a" * 64, True, 3, False, False)

    def test_refuses_a_link_without_a_target(self, upgraded: Engine) -> None:
        with pytest.raises(IntegrityError), upgraded.begin() as conn:
            conn.execute(text("UPDATE share_links SET model_id = NULL"))

    def test_downgrade_removes_only_the_links_that_open_a_collection(
        self, upgraded: Engine
    ) -> None:
        with upgraded.begin() as conn:
            seed_schema_row(conn, "collections", id=1, name="Hooks", slug="hooks")
            seed_schema_row(
                conn, "share_links", id=2, collection_id=1, token_hash="b" * 64
            )

        command.downgrade(
            _alembic_config(upgraded.url.render_as_string(hide_password=False)),
            PREVIOUS,
        )

        with upgraded.connect() as conn:
            links = conn.execute(text("SELECT id, model_id FROM share_links")).all()
        assert [tuple(link) for link in links] == [(1, 1)]
