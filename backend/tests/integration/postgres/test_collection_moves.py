"""Collection moves onto a trashed collection hold on PostgreSQL (#809).

``collections.path`` is unique across live and trashed rows. A rename or move
that reaches a trashed collection's name, or rewrites a descendant onto a path
another row holds, must be refused with a specific conflict before any row
changes. On PostgreSQL a failed flush would abort the whole transaction, so the
refusal has to come from the check, not from the unique index.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy.engine import make_url
from sqlmodel import Session, create_engine, select

from app.core.errors import ErrorKind, OperationError
from app.db.migrate import run_migrations
from app.db.models import Collection
from app.db.url import normalize_database_url
from app.modules.library import taxonomy
from tests.containers import postgres_url
from tests.factories import build_collection


@pytest.fixture
def pg_session() -> Iterator[Session]:
    """A session on a freshly migrated database of its own."""
    url = normalize_database_url(postgres_url())
    database = f"collection_moves_{uuid4().hex}"
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.exec_driver_sql(f'CREATE DATABASE "{database}"')
    isolated = (
        make_url(url).set(database=database).render_as_string(hide_password=False)
    )
    run_migrations(isolated)
    engine = create_engine(isolated)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.exec_driver_sql(f'DROP DATABASE "{database}" WITH (FORCE)')
        admin.dispose()


def _rows(session: Session) -> list[tuple[object, ...]]:
    session.expire_all()
    return [
        (row.id, row.name, row.slug, row.path, row.parent_id, row.deleted_at)
        for row in session.exec(select(Collection).order_by(Collection.id))
    ]


def _refusal(session: Session, moved: Collection, **change: object) -> OperationError:
    with pytest.raises(OperationError) as refused:
        taxonomy.move_collection(
            session,
            moved,
            parent=change.get("parent", None),  # type: ignore[arg-type]
            name=change.get("name", moved.name),  # type: ignore[arg-type]
        )
    session.rollback()
    return refused.value


class TestCollectionMovesOnPostgres:
    def test_refuses_the_name_of_a_trashed_sibling(self, pg_session: Session) -> None:
        parent = build_collection(pg_session, "Parent")
        build_collection(pg_session, "Child", parent=parent, trashed=True)
        other = build_collection(pg_session, "Other", parent=parent)
        before = _rows(pg_session)

        refused = _refusal(pg_session, other, parent=parent, name="child")

        assert (refused.detail, refused.kind) == (
            "collection_name_in_trash",
            ErrorKind.CONFLICT,
        )
        assert _rows(pg_session) == before

    def test_refuses_a_descendant_path_another_collection_holds(
        self, pg_session: Session
    ) -> None:
        build_collection(pg_session, "Ghost", slug="kid", path="beta/kid", trashed=True)
        alpha = build_collection(pg_session, "Alpha")
        build_collection(pg_session, "Kid", parent=alpha)
        before = _rows(pg_session)

        refused = _refusal(pg_session, alpha, name="Beta")

        assert (refused.detail, refused.kind) == (
            "collection_path_conflict",
            ErrorKind.CONFLICT,
        )
        assert _rows(pg_session) == before

    def test_moves_a_subtree_beside_a_trashed_collection_that_shares_its_slug(
        self, pg_session: Session
    ) -> None:
        build_collection(pg_session, "Дом", slug="model", trashed=True)
        workshop = build_collection(pg_session, "Workshop")
        mounts = build_collection(
            pg_session, "Крепления", parent=workshop, slug="model"
        )
        kid = build_collection(pg_session, "Kid", parent=mounts)

        taxonomy.move_collection(pg_session, mounts, parent=None, name=mounts.name)
        pg_session.commit()

        pg_session.expire_all()
        assert (mounts.path, kid.path) == ("model-2", "model-2/kid")
