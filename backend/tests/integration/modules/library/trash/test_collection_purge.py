"""What still needs a trashed Collection, and what its purge may detach (#815).

Every foreign key to ``collections.id`` either lets go when the collection is
purged or names the reason it cannot be. Before #815 a dismissed Pending
Import still pointed at its target, the purge met ``FOREIGN KEY constraint
failed`` and the API answered 500; a recursive delete's child collection did
the same to its parent in the scheduled purge. A refusal here must leave every
row as it was, and a restore must never put two collections of one name side
by side or bring a collection back under a trashed parent.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    Collection,
    CollectionPermission,
    CollectionRole,
    Document,
    InboxItem,
    InboxItemState,
    Model,
    MultipartModel,
    PrintRequest,
    ShareLink,
)
from app.modules.library import trash
from tests.factories import (
    build_collection,
    build_collection_share_link,
    build_document,
    build_external_library,
    build_inbox_item,
    build_model,
    build_multipart_model,
    build_print_request,
    build_user,
    grant_collection_role,
)

FINISHED = [InboxItemState.COMPLETED, InboxItemState.FAILED, InboxItemState.DISMISSED]
ACTIVE = [
    InboxItemState.CAPTURED,
    InboxItemState.RESOLVING,
    InboxItemState.REVIEW,
    InboxItemState.IMPORTING,
]


def _collection_ids(session: Session) -> set[int]:
    session.expire_all()
    return {int(row) for row in session.exec(select(Collection.id)).all()}


def _refusal(session: Session, collection: Collection) -> str:
    with pytest.raises(trash.PurgeConflictError) as refused:
        trash.hard_delete_collection(session, collection)
    session.rollback()
    return str(refused.value)


class TestCollectionPurgeBlocker:
    @pytest.mark.parametrize("state", ACTIVE)
    def test_names_an_active_import_targeting_the_collection(
        self, db_session: Session, state: InboxItemState
    ) -> None:
        owner = build_user(db_session, "importer")
        target = build_collection(db_session, "Target", trashed=True)
        build_inbox_item(db_session, owner, state=state, target_collection_id=target.id)

        assert (
            trash.collection_purge_blocker(db_session, target.id)
            == "collection_has_active_imports"
        )

    @pytest.mark.parametrize("state", FINISHED)
    def test_ignores_a_finished_import(
        self, db_session: Session, state: InboxItemState
    ) -> None:
        owner = build_user(db_session, "importer")
        target = build_collection(db_session, "Target", trashed=True)
        build_inbox_item(db_session, owner, state=state, target_collection_id=target.id)

        assert trash.collection_purge_blocker(db_session, target.id) is None

    def test_names_a_live_model(self, db_session: Session) -> None:
        target = build_collection(db_session, "Target", trashed=True)
        build_model(db_session, collection=target)

        assert (
            trash.collection_purge_blocker(db_session, target.id)
            == "collection_has_models"
        )

    def test_names_a_live_multipart_model(self, db_session: Session) -> None:
        target = build_collection(db_session, "Target", trashed=True)
        build_multipart_model(db_session, collection=target)

        assert (
            trash.collection_purge_blocker(db_session, target.id)
            == "collection_has_models"
        )

    def test_names_a_live_document(self, db_session: Session) -> None:
        target = build_collection(db_session, "Target", trashed=True)
        build_document(db_session, collection_id=target.id)

        assert (
            trash.collection_purge_blocker(db_session, target.id)
            == "collection_has_documents"
        )

    def test_names_an_external_library_filing_into_it(
        self, db_session: Session, tmp_path: Path
    ) -> None:
        target = build_collection(db_session, "Target", trashed=True)
        build_external_library(db_session, tmp_path, target_collection_id=target.id)

        assert (
            trash.collection_purge_blocker(db_session, target.id)
            == "collection_used_by_external_library"
        )

    def test_names_a_child_outside_the_purge(self, db_session: Session) -> None:
        parent = build_collection(db_session, "Parent", trashed=True)
        build_collection(db_session, "Child", parent=parent, trashed=True)

        assert (
            trash.collection_purge_blocker(db_session, parent.id)
            == "collection_has_children"
        )

    def test_accepts_a_child_purged_first(self, db_session: Session) -> None:
        parent = build_collection(db_session, "Parent", trashed=True)
        child = build_collection(db_session, "Child", parent=parent, trashed=True)

        assert (
            trash.collection_purge_blocker(db_session, parent.id, purging={child.id})
            is None
        )


class TestHardDeleteCollection:
    @pytest.mark.parametrize("state", FINISHED)
    def test_clears_a_finished_import_target(
        self, db_session: Session, state: InboxItemState
    ) -> None:
        owner = build_user(db_session, "importer")
        target = build_collection(db_session, "Target", trashed=True)
        item = build_inbox_item(
            db_session, owner, state=state, target_collection_id=target.id
        )
        target_id = target.id

        trash.hard_delete_collection(db_session, target)
        db_session.commit()

        db_session.expire_all()
        assert db_session.get(Collection, target_id) is None
        assert db_session.get(InboxItem, item.id).target_collection_id is None

    def test_refuses_an_active_import_without_changing_rows(
        self, db_session: Session
    ) -> None:
        owner = build_user(db_session, "importer")
        target = build_collection(db_session, "Target", trashed=True)
        item = build_inbox_item(
            db_session,
            owner,
            state=InboxItemState.IMPORTING,
            target_collection_id=target.id,
        )
        before = _collection_ids(db_session)

        assert _refusal(db_session, target) == "collection_has_active_imports"

        assert _collection_ids(db_session) == before
        assert db_session.get(InboxItem, item.id).target_collection_id == target.id

    @pytest.mark.parametrize("kind", [Model, MultipartModel, Document])
    def test_detaches_a_trashed_row_filed_in_it(
        self, db_session: Session, kind: type
    ) -> None:
        target = build_collection(db_session, "Target", trashed=True)
        if kind is Model:
            row = build_model(db_session, collection=target, trashed=True)
        elif kind is MultipartModel:
            row = build_multipart_model(db_session, collection=target, trashed=True)
        else:
            row = build_document(db_session, collection_id=target.id, trashed=True)

        trash.hard_delete_collection(db_session, target)
        db_session.commit()

        db_session.expire_all()
        kept = db_session.get(kind, row.id)
        assert kept.deleted_at is not None
        assert kept.collection_id is None

    def test_removes_the_grants_on_it(self, db_session: Session) -> None:
        member = build_user(db_session, "member")
        target = build_collection(db_session, "Target", trashed=True)
        grant_collection_role(db_session, member, target, CollectionRole.ADMIN)

        trash.hard_delete_collection(db_session, target)
        db_session.commit()

        assert db_session.exec(select(CollectionPermission)).all() == []

    def test_ends_its_public_links_with_their_requests(
        self, db_session: Session
    ) -> None:
        target = build_collection(db_session, "Target", trashed=True)
        link = build_collection_share_link(
            db_session, target, build_user(db_session), allow_requests=True
        )
        build_print_request(db_session, link, build_model(db_session))

        trash.hard_delete_collection(db_session, target)
        db_session.commit()

        assert db_session.exec(select(ShareLink)).all() == []
        assert db_session.exec(select(PrintRequest)).all() == []

    def test_refuses_a_remaining_child(self, db_session: Session) -> None:
        parent = build_collection(db_session, "Parent", trashed=True)
        build_collection(db_session, "Child", parent=parent, trashed=True)
        before = _collection_ids(db_session)

        assert _refusal(db_session, parent) == "collection_has_children"

        assert _collection_ids(db_session) == before


class TestRestoreCollection:
    def test_restores_the_descendants_trashed_with_it(
        self, db_session: Session
    ) -> None:
        deleted_at = utcnow()
        parent = build_collection(db_session, "Parent", trashed=deleted_at)
        child = build_collection(db_session, "Child", parent=parent, trashed=deleted_at)

        restored = trash.restore_collection(db_session, parent)
        db_session.commit()

        assert restored == sorted([parent.id, child.id])
        db_session.expire_all()
        assert db_session.get(Collection, child.id).deleted_at is None

    def test_keeps_a_descendant_trashed_earlier_in_the_trash(
        self, db_session: Session
    ) -> None:
        parent = build_collection(db_session, "Parent", trashed=utcnow())
        child = build_collection(
            db_session,
            "Child",
            parent=parent,
            trashed=utcnow() - timedelta(days=1),
        )

        trash.restore_collection(db_session, parent)
        db_session.commit()

        db_session.expire_all()
        assert db_session.get(Collection, parent.id).deleted_at is None
        assert db_session.get(Collection, child.id).deleted_at is not None

    def test_refuses_a_name_a_live_sibling_holds(self, db_session: Session) -> None:
        trashed = build_collection(db_session, "Shelf", slug="shelf", trashed=True)
        build_collection(db_session, "shelf", slug="shelf-2")

        with pytest.raises(trash.PurgeConflictError, match="collection_already_exists"):
            trash.restore_collection(db_session, trashed)
        db_session.rollback()

        assert db_session.get(Collection, trashed.id).deleted_at is not None

    def test_refuses_a_collection_under_a_trashed_parent(
        self, db_session: Session
    ) -> None:
        parent = build_collection(db_session, "Parent", trashed=True)
        child = build_collection(db_session, "Child", parent=parent, trashed=True)

        with pytest.raises(
            trash.PurgeConflictError, match="collection_parent_in_trash"
        ):
            trash.restore_collection(db_session, child)
        db_session.rollback()

        assert db_session.get(Collection, child.id).deleted_at is not None


class TestHardDeleteCollectionTree:
    def test_purges_the_trashed_descendants(self, db_session: Session) -> None:
        parent = build_collection(db_session, "Parent", trashed=True)
        child = build_collection(db_session, "Child", parent=parent, trashed=True)
        grandchild = build_collection(db_session, "Leaf", parent=child, trashed=True)
        expected = sorted([parent.id, child.id, grandchild.id])

        purged, _ = trash.hard_delete_collection_tree(db_session, parent)
        db_session.commit()

        assert sorted(purged) == expected
        assert _collection_ids(db_session).isdisjoint(expected)

    def test_refuses_a_live_descendant(self, db_session: Session) -> None:
        parent = build_collection(db_session, "Parent", trashed=True)
        build_collection(db_session, "Child", parent=parent)
        before = _collection_ids(db_session)

        with pytest.raises(trash.PurgeConflictError, match="collection_has_children"):
            trash.hard_delete_collection_tree(db_session, parent)
        db_session.rollback()

        assert _collection_ids(db_session) == before

    def test_a_blocked_descendant_keeps_the_whole_tree(
        self, db_session: Session
    ) -> None:
        owner = build_user(db_session, "importer")
        parent = build_collection(db_session, "Parent", trashed=True)
        child = build_collection(db_session, "Child", parent=parent, trashed=True)
        build_inbox_item(
            db_session,
            owner,
            state=InboxItemState.REVIEW,
            target_collection_id=child.id,
        )
        before = _collection_ids(db_session)

        with pytest.raises(
            trash.PurgeConflictError, match="collection_has_active_imports"
        ):
            trash.hard_delete_collection_tree(db_session, parent)
        db_session.rollback()

        assert _collection_ids(db_session) == before

    def test_refuses_a_live_collection(self, db_session: Session) -> None:
        live = build_collection(db_session, "Live")

        with pytest.raises(trash.PurgeConflictError, match="collection_not_in_trash"):
            trash.hard_delete_collection_tree(db_session, live)


class TestGcSoftDeleted:
    def test_purges_an_expired_parent_with_its_expired_child(
        self, db_session: Session
    ) -> None:
        expired = utcnow() - timedelta(days=2)
        parent = build_collection(db_session, "Parent", trashed=expired)
        child = build_collection(db_session, "Child", parent=parent, trashed=expired)
        ids = {parent.id, child.id}

        result = trash.gc_soft_deleted(retention_days=1)

        assert result["resources_blocked"] == 0
        assert _collection_ids(db_session).isdisjoint(ids)

    def test_skips_a_blocked_collection_with_its_reason(
        self, db_session: Session, caplog: pytest.LogCaptureFixture
    ) -> None:
        owner = build_user(db_session, "importer")
        target = build_collection(
            db_session, "Target", trashed=utcnow() - timedelta(days=2)
        )
        build_inbox_item(
            db_session,
            owner,
            state=InboxItemState.CAPTURED,
            target_collection_id=target.id,
        )

        with caplog.at_level(logging.WARNING):
            result = trash.gc_soft_deleted(retention_days=1)

        assert result["resources_blocked"] == 1
        assert target.id in _collection_ids(db_session)
        skipped = [
            record
            for record in caplog.records
            if record.getMessage() == "gc skipped blocked collection"
        ]
        assert [record.reason for record in skipped] == [
            "collection_has_active_imports"
        ]
