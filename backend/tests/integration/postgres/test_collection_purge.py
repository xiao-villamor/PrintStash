"""Collection purges past a finished Pending Import hold on PostgreSQL (#815).

A dismissed import kept pointing at its target collection, so purging that
collection failed its foreign key and the API answered 500. PostgreSQL checks
the key at the statement, not at commit, and a failed statement aborts the
whole transaction: the purge must release the reference before it deletes,
and refuse an active import before anything is written.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy.engine import make_url
from sqlmodel import Session, create_engine, select

from app.db.migrate import run_migrations
from app.db.models import Collection, InboxItem, InboxItemState
from app.db.url import normalize_database_url
from app.modules.library import trash
from tests.containers import postgres_url
from tests.factories import build_collection, build_inbox_item, build_user


@pytest.fixture
def pg_session() -> Iterator[Session]:
    """A session on a freshly migrated database of its own."""
    url = normalize_database_url(postgres_url())
    database = f"collection_purge_{uuid4().hex}"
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


class TestCollectionPurgeOnPostgres:
    def test_purges_a_collection_a_dismissed_import_targets(
        self, pg_session: Session
    ) -> None:
        owner = build_user(pg_session, "importer")
        parent = build_collection(pg_session, "Parent")
        child = build_collection(pg_session, "Child", parent=parent, trashed=True)
        item = build_inbox_item(
            pg_session,
            owner,
            state=InboxItemState.DISMISSED,
            target_collection_id=child.id,
        )
        child_id = child.id

        trash.hard_delete_collection_tree(pg_session, child)
        pg_session.commit()

        pg_session.expire_all()
        assert pg_session.get(Collection, child_id) is None
        assert pg_session.get(InboxItem, item.id).target_collection_id is None

    def test_refuses_an_active_import_without_aborting_the_transaction(
        self, pg_session: Session
    ) -> None:
        owner = build_user(pg_session, "importer")
        target = build_collection(pg_session, "Target", trashed=True)
        build_inbox_item(
            pg_session,
            owner,
            state=InboxItemState.IMPORTING,
            target_collection_id=target.id,
        )

        with pytest.raises(
            trash.PurgeConflictError, match="collection_has_active_imports"
        ):
            trash.hard_delete_collection_tree(pg_session, target)

        # The refusal came from the check, so the transaction is still usable.
        assert pg_session.exec(select(Collection.id)).all() == [target.id]
