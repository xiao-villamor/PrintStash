"""Restoration window pages preserve the cursor contract on PostgreSQL."""

import pytest
from sqlmodel import Session

from app.db.models import CollectionRole
from app.modules.library import outliner
from app.schemas.outliner import OutlinerQuery, OutlinerRestoreQuery
from tests._grouped_library import build_grouped_library, counted_in, shown_in
from tests.factories import (
    build_collection,
    build_model,
    build_user,
    grant_collection_role,
)

from .test_collection_tree import pg_session as pg_session


class TestRestore:
    @pytest.mark.parametrize(
        "viewer", [False, True], ids=["administrator", "granted-viewer"]
    )
    def test_restores_with_postgresql(self, pg_session: Session, viewer: bool):
        user = build_user(pg_session, superuser=not viewer)
        root = build_collection(pg_session, "Root")
        if viewer:
            grant_collection_role(pg_session, user, root, CollectionRole.VIEW)
        child = build_collection(pg_session, "Child", parent=root)
        first = build_model(pg_session, "A", collection=child)
        second = build_model(pg_session, "B", collection=child)

        restored = outliner.restore(
            pg_session,
            user,
            OutlinerRestoreQuery(
                expanded_paths=[root.path, child.path],
                limit=1,
            ),
        )
        page = next(
            level.page for level in restored.entries if level.collection_id == child.id
        )
        next_page = outliner.entries(
            pg_session,
            user,
            OutlinerQuery(
                collection_id=child.id,
                cursor=page.next_cursor,
                limit=1,
            ),
        )

        assert [node.id for node in restored.collections[0].page.items] == [root.id]
        assert restored.collections[0].page.items[0].subtree_entry_count == 2
        assert [entry.id for entry in page.items + next_page.items] == [
            first.id,
            second.id,
        ]
        assert next_page.next_cursor is None


class TestGroupedCounts:
    @pytest.mark.parametrize(
        "viewer", [False, True], ids=["administrator", "granted-viewer"]
    )
    def test_matches_the_cards_of_each_folder(self, pg_session: Session, viewer: bool):
        library = build_grouped_library(pg_session)
        user = library.reader if viewer else build_user(pg_session, superuser=True)
        cards = {
            name: len(shown_in(pg_session, user, folder))
            for name, folder in library.folders.items()
        }

        paged, restored = counted_in(pg_session, user, library)

        assert {name: paged[name] for name in cards} == cards
        assert {name: restored[name] for name in cards} == cards
        assert cards == {"tools": 4, "leaves": 2, "kits": 2}
