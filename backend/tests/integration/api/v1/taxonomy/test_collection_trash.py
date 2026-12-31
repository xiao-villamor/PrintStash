"""The collection Trash: who sees a trashed collection and what they can do (#815).

A trashed collection keeps its name and path reserved until it is purged, so
an administrator who cannot find it cannot free either. The Trash lists the
top of each trashed tree for the users who could have deleted it, Collection
admins, and its restore and purge answer with a specific conflict instead of
a duplicate sibling or a 500.
"""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import Collection, CollectionRole, InboxItem, InboxItemState
from tests.factories import (
    bearer,
    build_collection,
    build_inbox_item,
    build_user,
    grant_collection_role,
)


class TestListCollectionTrash:
    def test_requires_authentication(self, client: TestClient) -> None:
        assert client.get("/api/v1/collections/trash").status_code == 401

    def test_lists_a_trashed_root_collection(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        trashed = build_collection(db_session, "Old prints", trashed=True)

        response = client.get("/api/v1/collections/trash", headers=auth_headers)

        assert response.status_code == 200, response.text
        [row] = response.json()
        assert (row["id"], row["name"], row["parent_path"]) == (
            trashed.id,
            "Old prints",
            None,
        )

    def test_lists_only_the_top_of_a_trashed_tree(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        shelf = build_collection(db_session, "Shelf")
        deleted_at = utcnow()
        parent = build_collection(
            db_session, "Parent", parent=shelf, trashed=deleted_at
        )
        build_collection(db_session, "Child", parent=parent, trashed=deleted_at)

        response = client.get("/api/v1/collections/trash", headers=auth_headers)

        assert [
            (row["id"], row["parent_path"], row["descendant_count"])
            for row in response.json()
        ] == [(parent.id, "shelf", 1)]

    def test_omits_a_collection_the_user_only_edits(
        self, client: TestClient, db_session: Session
    ) -> None:
        editor = build_user(db_session, "editor")
        shelf = build_collection(db_session, "Shelf")
        grant_collection_role(db_session, editor, shelf, CollectionRole.EDIT)
        build_collection(db_session, "Gone", parent=shelf, trashed=True)

        response = client.get("/api/v1/collections/trash", headers=bearer(editor))

        assert response.json() == []

    def test_lists_a_collection_the_user_administers_through_its_parent(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "shelf-admin")
        shelf = build_collection(db_session, "Shelf")
        grant_collection_role(db_session, admin, shelf, CollectionRole.ADMIN)
        gone = build_collection(db_session, "Gone", parent=shelf, trashed=True)

        response = client.get("/api/v1/collections/trash", headers=bearer(admin))

        assert [row["id"] for row in response.json()] == [gone.id]

    def test_lists_a_collection_the_user_administered_directly(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, "own-admin")
        gone = build_collection(db_session, "Gone", trashed=True)
        grant_collection_role(db_session, admin, gone, CollectionRole.ADMIN)

        response = client.get("/api/v1/collections/trash", headers=bearer(admin))

        assert [row["id"] for row in response.json()] == [gone.id]


class TestRestoreCollection:
    def test_requires_authentication(
        self, client: TestClient, db_session: Session
    ) -> None:
        trashed = build_collection(db_session, "Old prints", trashed=True)

        response = client.post(f"/api/v1/collections/{trashed.id}/restore")

        assert response.status_code == 401
        db_session.expire_all()
        assert db_session.get(Collection, trashed.id).deleted_at is not None

    def test_restores_a_trashed_collection(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        trashed = build_collection(db_session, "Old prints", trashed=True)

        response = client.post(
            f"/api/v1/collections/{trashed.id}/restore", headers=auth_headers
        )

        assert response.status_code == 204, response.text
        db_session.expire_all()
        assert db_session.get(Collection, trashed.id).deleted_at is None

    def test_refuses_a_name_a_live_sibling_holds(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        trashed = build_collection(db_session, "Shelf", slug="shelf", trashed=True)
        build_collection(db_session, "Shelf", slug="shelf-2")

        response = client.post(
            f"/api/v1/collections/{trashed.id}/restore", headers=auth_headers
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "collection_already_exists"
        db_session.expire_all()
        assert db_session.get(Collection, trashed.id).deleted_at is not None

    def test_refuses_a_live_collection(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        live = build_collection(db_session, "Live")

        response = client.post(
            f"/api/v1/collections/{live.id}/restore", headers=auth_headers
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "collection_not_in_trash"

    def test_denies_a_user_who_only_edits(
        self, client: TestClient, db_session: Session
    ) -> None:
        editor = build_user(db_session, "editor")
        shelf = build_collection(db_session, "Shelf")
        grant_collection_role(db_session, editor, shelf, CollectionRole.EDIT)
        gone = build_collection(db_session, "Gone", parent=shelf, trashed=True)

        response = client.post(
            f"/api/v1/collections/{gone.id}/restore", headers=bearer(editor)
        )

        assert response.status_code == 403
        db_session.expire_all()
        assert db_session.get(Collection, gone.id).deleted_at is not None


class TestPurgeCollection:
    def test_requires_authentication(
        self, client: TestClient, db_session: Session
    ) -> None:
        trashed = build_collection(db_session, "Old prints", trashed=True)

        response = client.delete(f"/api/v1/collections/{trashed.id}/purge")

        assert response.status_code == 401
        db_session.expire_all()
        assert db_session.get(Collection, trashed.id) is not None

    def test_purges_a_collection_a_dismissed_import_targets(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        owner = build_user(db_session, "importer")
        parent = build_collection(db_session, "Parent")
        child = build_collection(db_session, "Child", parent=parent, trashed=True)
        item = build_inbox_item(
            db_session,
            owner,
            state=InboxItemState.DISMISSED,
            target_collection_id=child.id,
        )
        child_id = child.id

        response = client.delete(
            f"/api/v1/collections/{child_id}/purge", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert response.json()["purged_collection_ids"] == [child_id]
        db_session.expire_all()
        assert db_session.get(Collection, child_id) is None
        assert db_session.get(InboxItem, item.id).target_collection_id is None

    def test_refuses_a_collection_an_active_import_targets(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        owner = build_user(db_session, "importer")
        target = build_collection(db_session, "Target", trashed=True)
        build_inbox_item(
            db_session,
            owner,
            state=InboxItemState.CAPTURED,
            target_collection_id=target.id,
        )

        response = client.delete(
            f"/api/v1/collections/{target.id}/purge", headers=auth_headers
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "collection_has_active_imports"
        db_session.expire_all()
        assert db_session.get(Collection, target.id) is not None

    def test_denies_a_user_who_only_edits(
        self, client: TestClient, db_session: Session
    ) -> None:
        editor = build_user(db_session, "editor")
        shelf = build_collection(db_session, "Shelf")
        grant_collection_role(db_session, editor, shelf, CollectionRole.EDIT)
        gone = build_collection(db_session, "Gone", parent=shelf, trashed=True)

        response = client.delete(
            f"/api/v1/collections/{gone.id}/purge", headers=bearer(editor)
        )

        assert response.status_code == 403
        db_session.expire_all()
        assert db_session.get(Collection, gone.id) is not None
