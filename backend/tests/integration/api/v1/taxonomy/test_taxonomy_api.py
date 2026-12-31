"""API-level tests for collection/tag endpoints — error branches and
merge/rename/permission paths not covered by tests/test_taxonomy.py
(service-only) or tests/test_collection_rbac.py (RBAC-focused)."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pytest
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.api.command_actor import CommandActor
from app.api.v1 import taxonomy as taxonomy_router
from app.core.config import _overlay
from app.db.models import (
    Collection,
    CollectionRole,
    ExternalLibraryTombstone,
    MultipartModel,
)
from app.modules.library import taxonomy
from app.modules.storage.storage_backend.runtime import get_backend
from tests._statements import StatementLog
from tests.factories import (
    bearer,
    build_collection,
    build_document,
    build_external_library,
    build_file,
    build_model,
    build_user,
    grant_collection_role,
)
from tests.factories.protocols import (
    GrantRole,
    HeadersFor,
    MakeCollection,
    MakeModel,
    MakeUser,
)


def _set_thumb_root(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / ".printstash-storage-root.json").write_text(
        json.dumps(
            {
                "format": 1,
                "installation": str(_overlay.get("storage_identity") or "a" * 64),
                "role": "thumb",
            }
        ),
        encoding="utf-8",
    )
    _overlay["thumb_dir"] = path


class TestListCollections:
    def test_list_empty(self, client: TestClient, auth_headers: dict[str, str]) -> None:
        resp = client.get("/api/v1/collections", headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json() == []

    def test_list_with_model_counts(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        parent = taxonomy.resolve_or_create_collection(db_session, "Functional")
        child = taxonomy.resolve_or_create_collection(db_session, "Functional/Brackets")
        assert parent is not None and child is not None
        build_model(
            db_session, name="m1", slug="m1", hash="a" * 64, collection_id=child.id
        )
        db_session.commit()

        resp = client.get("/api/v1/collections", headers=auth_headers)
        assert resp.status_code == 200
        by_path = {c["path"]: c for c in resp.json()}
        assert by_path["functional/brackets"]["model_count"] == 1
        # subtree total rolls up into the parent
        assert by_path["functional"]["model_count"] == 1

    def test_non_superuser_no_access_returns_empty(
        self, client: TestClient, db_session: Session
    ) -> None:
        taxonomy.resolve_or_create_collection(db_session, "Private")
        user = build_user(db_session, "no-access")
        resp = client.get("/api/v1/collections", headers=bearer(user))
        assert resp.status_code == 200
        assert resp.json() == []

    def test_non_superuser_with_access_sees_counts(
        self, client: TestClient, db_session: Session
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "Granted")
        assert col is not None
        build_model(
            db_session, name="gm", slug="gm", hash="f" * 64, collection_id=col.id
        )
        user = build_user(db_session, "granted-viewer")
        grant_collection_role(db_session, user, col, CollectionRole.VIEW)

        resp = client.get("/api/v1/collections", headers=bearer(user))
        assert resp.status_code == 200
        body = resp.json()
        assert len(body) == 1
        assert body[0]["model_count"] == 1

    def test_leaves_a_trashed_model_out_of_the_counts(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_collection: MakeCollection,
        make_model: MakeModel,
    ) -> None:
        shelf = make_collection("Shelf")
        make_model("Kept", collection=shelf)
        make_model("Binned", collection=shelf, trashed=True)

        resp = client.get("/api/v1/collections", headers=auth_headers)

        assert [c["model_count"] for c in resp.json()] == [1], resp.text

    def test_reports_a_role_inherited_from_a_granted_ancestor(
        self,
        client: TestClient,
        make_collection: MakeCollection,
        make_user: MakeUser,
        grant_role: GrantRole,
        headers_for: HeadersFor,
    ) -> None:
        parent = make_collection("Functional")
        make_collection("Brackets", parent=parent)
        user = make_user("inheriting-editor")
        grant_role(user, parent, CollectionRole.EDIT)

        resp = client.get("/api/v1/collections", headers=headers_for(user))

        roles = {c["path"]: c["effective_role"] for c in resp.json()}
        assert roles == {"functional": "edit", "functional/brackets": "edit"}, resp.text

    def test_counts_each_visible_collection_by_identity(
        self,
        client: TestClient,
        make_collection: MakeCollection,
        make_model: MakeModel,
        make_user: MakeUser,
        grant_role: GrantRole,
        headers_for: HeadersFor,
    ) -> None:
        viewer = make_user("leaf-viewer")
        parent = make_collection("Visible")
        leaf = make_collection("Parts", parent=parent)
        private = make_collection("Parts", parent=make_collection("Private"))
        grant_role(viewer, parent, CollectionRole.VIEW)
        make_model("Root part", collection=parent)
        make_model("Leaf part", collection=leaf)
        make_model("Discarded", collection=leaf, trashed=True)
        make_model("Other part", collection=private)

        response = client.get("/api/v1/collections", headers=headers_for(viewer))

        assert response.status_code == 200
        assert [
            (row["id"], row["path"], row["parent_id"], row["model_count"])
            for row in response.json()
        ] == [
            (parent.id, "visible", None, 2),
            (leaf.id, "visible/parts", parent.id, 1),
        ]

    def test_runs_the_same_statements_however_many_collections_it_lists(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_collection: MakeCollection,
        make_model: MakeModel,
        sql_statements: StatementLog,
    ) -> None:
        root = make_collection("Root")
        make_model("First", collection=make_collection("Leaf", parent=root))
        with sql_statements.recording():
            client.get("/api/v1/collections", headers=auth_headers)
        small = sql_statements.count
        leaves = [make_collection(f"Leaf {n}", parent=root) for n in range(30)]
        [make_model(f"Model {n}", collection=leaf) for n, leaf in enumerate(leaves)]

        with sql_statements.recording():
            resp = client.get("/api/v1/collections", headers=auth_headers)

        assert len(resp.json()) == 32, resp.text
        assert sql_statements.count == small

    def test_binds_no_parameter_per_visible_collection(
        self,
        client: TestClient,
        make_collection: MakeCollection,
        make_user: MakeUser,
        grant_role: GrantRole,
        headers_for: HeadersFor,
        sql_statements: StatementLog,
    ) -> None:
        root = make_collection("Shared")
        [make_collection(f"Leaf {n}", parent=root) for n in range(30)]
        user = make_user("wide-viewer")
        grant_role(user, root, CollectionRole.VIEW)

        with sql_statements.recording():
            resp = client.get("/api/v1/collections", headers=headers_for(user))

        # An id list bound into a query would carry all 31 visible collections.
        assert len(resp.json()) == 31, resp.text
        assert sql_statements.max_bound_parameters < 31


class TestCreateCollection:
    def test_create_root_requires_superuser(
        self, client: TestClient, db_session: Session
    ) -> None:
        user = build_user(db_session, "writer")
        resp = client.post(
            "/api/v1/collections", json={"name": "Root"}, headers=bearer(user)
        )
        assert resp.status_code == 403
        assert resp.json()["detail"] == "root_collection_admin_required"

    def test_create_root_slash_only_name_is_rejected(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        # "/" contains a slash so it takes the root-with-slash path, but
        # resolve_or_create_collection() finds no real segments -> 400.
        resp = client.post(
            "/api/v1/collections", json={"name": "/"}, headers=auth_headers
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "collection_name_required"

    def test_create_root_with_slash_requires_superuser(
        self, client: TestClient, db_session: Session
    ) -> None:
        user = build_user(db_session, "writer")
        resp = client.post(
            "/api/v1/collections",
            json={"name": "Functional/Brackets"},
            headers=bearer(user),
        )
        assert resp.status_code == 403

    def test_create_root_with_slash_as_superuser(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        resp = client.post(
            "/api/v1/collections",
            json={"name": "Functional/Brackets"},
            headers=auth_headers,
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["path"] == "functional/brackets"

    def test_create_with_missing_parent_404(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        resp = client.post(
            "/api/v1/collections",
            json={"name": "Child", "parent_id": 999},
            headers=auth_headers,
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "parent_not_found"

    def test_create_duplicate_path_conflict(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        client.post("/api/v1/collections", json={"name": "Root"}, headers=auth_headers)
        resp = client.post(
            "/api/v1/collections", json={"name": "Root"}, headers=auth_headers
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "collection_already_exists"

    def test_create_revives_trashed_collection(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        from app.core.time import utcnow

        col = taxonomy.resolve_or_create_collection(db_session, "Archive")
        assert col is not None
        col.deleted_at = utcnow()
        db_session.add(col)
        db_session.commit()

        resp = client.post(
            "/api/v1/collections", json={"name": "Archive"}, headers=auth_headers
        )
        assert resp.status_code == 201
        assert resp.json()["id"] == col.id


class TestMoveCollection:
    def test_move_not_found(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        resp = client.patch(
            "/api/v1/collections/999", json={"name": "X"}, headers=auth_headers
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "collection_not_found"

    def test_rename_blank_name_rejected(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "Widgets")
        assert col is not None
        resp = client.patch(
            f"/api/v1/collections/{col.id}", json={"name": "   "}, headers=auth_headers
        )
        assert resp.status_code == 422
        assert resp.json()["detail"] == "collection_name_required"

    def test_move_missing_new_parent_404(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "Widgets")
        assert col is not None
        resp = client.patch(
            f"/api/v1/collections/{col.id}",
            json={"parent_id": 999},
            headers=auth_headers,
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "parent_not_found"

    def test_move_into_own_subtree_rejected(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        parent = taxonomy.resolve_or_create_collection(db_session, "Parent")
        child = taxonomy.resolve_or_create_collection(db_session, "Parent/Child")
        assert parent is not None and child is not None
        resp = client.patch(
            f"/api/v1/collections/{parent.id}",
            json={"parent_id": child.id},
            headers=auth_headers,
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "circular_reference"

    def test_move_to_root_requires_superuser(
        self, client: TestClient, db_session: Session
    ) -> None:
        parent = taxonomy.resolve_or_create_collection(db_session, "Parent")
        child = taxonomy.resolve_or_create_collection(db_session, "Parent/Child")
        assert parent is not None and child is not None
        user = build_user(db_session, "writer")
        grant_collection_role(db_session, user, child, CollectionRole.ADMIN)
        resp = client.patch(
            f"/api/v1/collections/{child.id}",
            json={"parent_id": None},
            headers=bearer(user),
        )
        assert resp.status_code == 403
        assert resp.json()["detail"] == "root_collection_admin_required"

    def test_move_no_op_returns_current(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "Same")
        assert col is not None
        resp = client.patch(
            f"/api/v1/collections/{col.id}",
            json={"name": "Same"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["path"] == "same"

    def test_rename_keeping_same_parent_updates_path(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        # parent_id unchanged (not in payload) but name changes: exercises the
        # "new_parent_id is not None" branch without a parent move.
        parent = taxonomy.resolve_or_create_collection(db_session, "Fam")
        child = taxonomy.resolve_or_create_collection(db_session, "Fam/Kid")
        assert parent is not None and child is not None
        resp = client.patch(
            f"/api/v1/collections/{child.id}",
            json={"name": "Renamed"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["path"] == "fam/renamed"

    def test_move_target_path_collision(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        taxonomy.resolve_or_create_collection(db_session, "Taken")
        other = taxonomy.resolve_or_create_collection(db_session, "Other")
        assert other is not None
        resp = client.patch(
            f"/api/v1/collections/{other.id}",
            json={"name": "Taken"},
            headers=auth_headers,
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "collection_already_exists"

    def test_rename_updates_descendant_paths(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        parent = taxonomy.resolve_or_create_collection(db_session, "Old")
        child = taxonomy.resolve_or_create_collection(db_session, "Old/Kid")
        assert parent is not None and child is not None
        resp = client.patch(
            f"/api/v1/collections/{parent.id}",
            json={"name": "New"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["path"] == "new"
        db_session.refresh(child)
        assert child.path == "new/kid"


class TestCollectionNamesThatShareASlug:
    """Distinct names can share a slug: every Cyrillic or CJK name slugs to
    ``model``. The name decides whether two collections clash; the path is
    allocated (#785)."""

    def test_move_to_root_allocates_a_free_path_for_a_distinct_name(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        home = build_collection(db_session, "Дом", slug="model")
        workshop = build_collection(db_session, "Workshop")
        mounts = build_collection(
            db_session, "Крепления", parent=workshop, slug="model"
        )
        brackets = build_collection(db_session, "Brackets", parent=mounts)

        resp = client.patch(
            f"/api/v1/collections/{mounts.id}",
            json={"parent_id": None},
            headers=auth_headers,
        )

        assert resp.status_code == 200, resp.text
        assert (resp.json()["id"], resp.json()["name"], resp.json()["path"]) == (
            mounts.id,
            "Крепления",
            "model-2",
        )
        db_session.expire_all()
        assert (mounts.parent_id, brackets.path, home.path) == (
            None,
            "model-2/brackets",
            "model",
        )

    def test_move_keeps_a_suffixed_slug_that_is_free_at_the_destination(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        source = build_collection(db_session, "Workshop")
        target = build_collection(db_session, "Storage")
        moved = build_collection(db_session, "Крепления", parent=source, slug="model-3")

        resp = client.patch(
            f"/api/v1/collections/{moved.id}",
            json={"parent_id": target.id},
            headers=auth_headers,
        )

        assert (resp.status_code, resp.json()["path"]) == (200, "storage/model-3")

    @pytest.mark.parametrize("existing_name", ["Крепления", "КРЕПЛЕНИЯ"])
    def test_move_refuses_a_destination_that_already_has_the_name(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        existing_name: str,
    ) -> None:
        build_collection(db_session, existing_name, slug="model-2")
        workshop = build_collection(db_session, "Workshop")
        moved = build_collection(db_session, "Крепления", parent=workshop, slug="model")

        resp = client.patch(
            f"/api/v1/collections/{moved.id}",
            json={"parent_id": None},
            headers=auth_headers,
        )

        assert (resp.status_code, resp.json()["detail"]) == (
            409,
            "collection_already_exists",
        )
        db_session.expire_all()
        assert (moved.parent_id, moved.path) == (workshop.id, "workshop/model")

    def test_move_leaves_a_trashed_collection_path_reserved(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        trashed_home = build_collection(db_session, "Дом", slug="model", trashed=True)
        workshop = build_collection(db_session, "Workshop")
        moved = build_collection(db_session, "Крепления", parent=workshop, slug="model")

        resp = client.patch(
            f"/api/v1/collections/{moved.id}",
            json={"parent_id": None},
            headers=auth_headers,
        )

        assert (resp.status_code, resp.json()["path"]) == (200, "model-2")
        db_session.expire_all()
        assert (trashed_home.name, trashed_home.path) == ("Дом", "model")
        assert trashed_home.deleted_at is not None

    def test_rename_allocates_a_free_path_for_a_distinct_name(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        build_collection(db_session, "Дом", slug="model")
        renamed = build_collection(db_session, "Workshop")

        resp = client.patch(
            f"/api/v1/collections/{renamed.id}",
            json={"name": "Мастерская"},
            headers=auth_headers,
        )

        assert (resp.status_code, resp.json()["name"], resp.json()["path"]) == (
            200,
            "Мастерская",
            "model-2",
        )

    def test_rename_within_the_same_slug_keeps_the_path(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        renamed = build_collection(db_session, "Дом", slug="model")

        resp = client.patch(
            f"/api/v1/collections/{renamed.id}",
            json={"name": "Мастерская"},
            headers=auth_headers,
        )

        assert (resp.status_code, resp.json()["path"]) == (200, "model")

    def test_rename_refuses_a_sibling_name_that_differs_only_in_case(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        build_collection(db_session, "Taken")
        other = build_collection(db_session, "Other")

        resp = client.patch(
            f"/api/v1/collections/{other.id}",
            json={"name": "TAKEN"},
            headers=auth_headers,
        )

        assert (resp.status_code, resp.json()["detail"]) == (
            409,
            "collection_already_exists",
        )

    @pytest.mark.parametrize(
        ("first", "second", "paths"),
        [
            ("Дом", "Крепления", ("model", "model-2")),
            ("打印件", "工具", ("model", "model-2")),
            ("日本", "ねじ", ("model", "model-2")),
            ("ネジ", "ツール", ("model", "model-2")),
            ("PLA", "PLA 支架", ("pla", "pla-2")),
            ("部品 2", "工具 2", ("2", "2-2")),
        ],
        ids=["cyrillic", "chinese", "kanji-hiragana", "katakana", "mixed", "digits"],
    )
    def test_create_allocates_a_free_path_for_a_distinct_name(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        first: str,
        second: str,
        paths: tuple[str, str],
    ) -> None:
        created = [
            client.post(
                "/api/v1/collections", json={"name": name}, headers=auth_headers
            )
            for name in (first, second)
        ]

        assert [
            (resp.status_code, resp.json()["name"], resp.json()["path"])
            for resp in created
        ] == [(201, first, paths[0]), (201, second, paths[1])]

    def test_create_never_revives_a_trashed_collection_with_another_name(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        trashed_home = build_collection(db_session, "Дом", slug="model", trashed=True)

        resp = client.post(
            "/api/v1/collections", json={"name": "Крепления"}, headers=auth_headers
        )

        assert resp.status_code == 201, resp.text
        assert (resp.json()["path"], resp.json()["id"] != trashed_home.id) == (
            "model-2",
            True,
        )
        db_session.expire_all()
        assert (trashed_home.name, trashed_home.path) == ("Дом", "model")
        assert trashed_home.deleted_at is not None

    def test_create_refuses_a_sibling_name_that_differs_only_in_case(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        parent = build_collection(db_session, "Workshop")
        build_collection(db_session, "Дом", parent=parent, slug="model")

        resp = client.post(
            "/api/v1/collections",
            json={"name": "ДОМ", "parent_id": parent.id},
            headers=auth_headers,
        )

        assert (resp.status_code, resp.json()["detail"]) == (
            409,
            "collection_already_exists",
        )

    @pytest.mark.parametrize(
        ("first", "second"),
        [("打印件", "工具"), ("My Parts", "My-Parts")],
        ids=["chinese", "latin"],
    )
    def test_create_with_a_path_keeps_distinct_names_apart(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        first: str,
        second: str,
    ) -> None:
        created = [
            client.post(
                "/api/v1/collections",
                json={"name": f"Workshop/{name}"},
                headers=auth_headers,
            )
            for name in (first, second)
        ]

        assert [resp.status_code for resp in created] == [201, 201]
        assert [resp.json()["name"] for resp in created] == [first, second]
        assert created[0].json()["id"] != created[1].json()["id"]

    def test_create_with_a_path_reuses_a_segment_of_the_same_name(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        first = client.post(
            "/api/v1/collections",
            json={"name": "Workshop/Brackets"},
            headers=auth_headers,
        )
        again = client.post(
            "/api/v1/collections",
            json={"name": " workshop / BRACKETS "},
            headers=auth_headers,
        )

        assert (again.status_code, again.json()["id"], again.json()["path"]) == (
            201,
            first.json()["id"],
            "workshop/brackets",
        )

    def test_create_with_a_path_never_revives_a_trashed_collection_with_another_name(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        workshop = build_collection(db_session, "Workshop")
        trashed_print = build_collection(
            db_session, "打印件", parent=workshop, slug="model", trashed=True
        )

        resp = client.post(
            "/api/v1/collections",
            json={"name": "Workshop/工具"},
            headers=auth_headers,
        )

        assert (resp.status_code, resp.json()["name"], resp.json()["path"]) == (
            201,
            "工具",
            "workshop/model-2",
        )
        db_session.expire_all()
        assert (trashed_print.name, trashed_print.deleted_at is not None) == (
            "打印件",
            True,
        )

    def test_create_with_a_path_revives_a_trashed_segment_of_the_same_name(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        workshop = build_collection(db_session, "Workshop", trashed=True)

        resp = client.post(
            "/api/v1/collections",
            json={"name": "Workshop/工具"},
            headers=auth_headers,
        )

        assert resp.status_code == 201, resp.text
        db_session.expire_all()
        assert (workshop.deleted_at, resp.json()["parent_id"]) == (None, workshop.id)


class TestCollectionMovesOntoTrashedCollections:
    """A trashed collection keeps its name and path until it is restored or
    purged. Renaming or moving onto either answers a specific 409 and leaves
    every row as it was, never a 500 from the unique path index (#809)."""

    @staticmethod
    def _rows(db_session: Session) -> list[tuple[object, ...]]:
        db_session.expire_all()
        return [
            (row.id, row.name, row.slug, row.path, row.parent_id, row.deleted_at)
            for row in db_session.exec(select(Collection).order_by(Collection.id))
        ]

    @pytest.mark.parametrize("operation", ["rename", "move"])
    def test_refuses_the_name_of_a_trashed_sibling(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        operation: str,
    ) -> None:
        parent = build_collection(db_session, "Parent")
        build_collection(db_session, "Child", parent=parent, trashed=True)
        if operation == "rename":
            target = build_collection(db_session, "Other", parent=parent)
            payload: dict[str, object] = {"name": "child"}
        else:
            target = build_collection(db_session, "Child")
            payload = {"parent_id": parent.id}
        before = self._rows(db_session)

        resp = client.patch(
            f"/api/v1/collections/{target.id}", json=payload, headers=auth_headers
        )

        assert (resp.status_code, resp.json()["detail"]) == (
            409,
            "collection_name_in_trash",
        )
        assert self._rows(db_session) == before

    def test_refuses_to_create_a_collection_inside_a_trashed_one(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        parent = build_collection(db_session, "Gone", trashed=True)

        resp = client.post(
            "/api/v1/collections",
            json={"name": "Child", "parent_id": parent.id},
            headers=auth_headers,
        )

        assert resp.status_code == 404, resp.text

    def test_a_refused_child_leaves_the_trashed_parent_purgeable(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        parent = build_collection(db_session, "Gone", trashed=True)
        client.post(
            "/api/v1/collections",
            json={"name": "Child", "parent_id": parent.id},
            headers=auth_headers,
        )

        purged = client.delete(
            f"/api/v1/collections/{parent.id}/purge", headers=auth_headers
        )

        assert purged.status_code in (200, 204), purged.text

    def test_refuses_to_move_a_collection_inside_a_trashed_one(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        parent = build_collection(db_session, "Gone", trashed=True)
        target = build_collection(db_session, "Child")
        before = self._rows(db_session)

        resp = client.patch(
            f"/api/v1/collections/{target.id}",
            json={"parent_id": parent.id},
            headers=auth_headers,
        )

        assert (resp.status_code, resp.json()["detail"]) == (404, "parent_not_found")
        assert self._rows(db_session) == before

    def test_moves_a_live_collection_out_of_a_trashed_parent(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        parent = build_collection(db_session, "Gone", trashed=True)
        stranded = build_collection(db_session, "Child", parent=parent)

        resp = client.patch(
            f"/api/v1/collections/{stranded.id}",
            json={"parent_id": None},
            headers=auth_headers,
        )

        assert (resp.status_code, resp.json()["parent_id"]) == (200, None)

    @pytest.mark.parametrize("operation", ["rename", "move"])
    def test_refuses_a_descendant_path_another_collection_holds(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        operation: str,
    ) -> None:
        # An orphan: its parent was purged, but the row still holds the path
        # the moved collection's child would take.
        build_collection(db_session, "Ghost", slug="kid", path="beta/kid", trashed=True)
        if operation == "rename":
            moved = build_collection(db_session, "Alpha")
            payload: dict[str, object] = {"name": "Beta"}
        else:
            workshop = build_collection(db_session, "Workshop")
            moved = build_collection(db_session, "Beta", parent=workshop)
            payload = {"parent_id": None}
        build_collection(db_session, "Kid", parent=moved)
        before = self._rows(db_session)

        resp = client.patch(
            f"/api/v1/collections/{moved.id}", json=payload, headers=auth_headers
        )

        assert (resp.status_code, resp.json()["detail"]) == (
            409,
            "collection_path_conflict",
        )
        assert self._rows(db_session) == before


class TestCollectionTextLimits:
    """The collection API accepts what PostgreSQL stores (#633)."""

    def test_creates_a_collection_with_the_longest_accepted_name(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        name = "Seraphine the Tidecaller " * 10

        resp = client.post(
            "/api/v1/collections", json={"name": name[:255]}, headers=auth_headers
        )

        assert (resp.status_code, len(resp.json()["slug"])) == (201, 128)

    def test_refuses_a_rename_that_pushes_a_descendant_past_the_path_limit(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        deep = "/".join(f"{index:02d}" + "d" * 120 for index in range(16))
        parent = taxonomy.resolve_or_create_collection(db_session, "p")
        taxonomy.resolve_or_create_collection(db_session, f"p/{deep}")
        assert parent is not None

        resp = client.patch(
            f"/api/v1/collections/{parent.id}",
            json={"name": "q" * 100},
            headers=auth_headers,
        )

        assert (resp.status_code, resp.json()["detail"]) == (
            400,
            "collection_path_too_long",
        )

    def test_a_refused_rename_keeps_every_path(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        deep = "/".join(f"{index:02d}" + "d" * 120 for index in range(16))
        parent = taxonomy.resolve_or_create_collection(db_session, "p")
        leaf = taxonomy.resolve_or_create_collection(db_session, f"p/{deep}")
        assert parent is not None and leaf is not None
        before = leaf.path

        client.patch(
            f"/api/v1/collections/{parent.id}",
            json={"name": "q" * 100},
            headers=auth_headers,
        )

        db_session.expire_all()
        assert (parent.path, leaf.path) == ("p", before)


class TestTagTextLimits:
    def test_creates_a_tag_with_the_longest_accepted_name(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        resp = client.post(
            "/api/v1/tags", json={"name": "t" * 255}, headers=auth_headers
        )

        assert resp.status_code == 201

    def test_refuses_a_tag_longer_than_its_column_on_a_collection(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        collection = taxonomy.resolve_or_create_collection(db_session, "Tagged")
        assert collection is not None

        resp = client.put(
            f"/api/v1/collections/{collection.id}/tags",
            json={"tags": ["t" * 256]},
            headers=auth_headers,
        )

        assert (resp.status_code, resp.json()["detail"]) == (400, "tag_name_too_long")


class TestCollectionReadme:
    def test_a_collection_readme_round_trips(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "Docs")
        assert col is not None
        put = client.put(
            f"/api/v1/collections/{col.id}/readme",
            json={"readme": "# Hello"},
            headers=auth_headers,
        )
        assert put.status_code == 200
        assert put.json()["readme"] == "# Hello"
        get = client.get(f"/api/v1/collections/{col.id}/readme", headers=auth_headers)
        assert get.status_code == 200
        assert get.json()["readme"] == "# Hello"

    def test_set_empty_readme_stores_null(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "Docs2")
        assert col is not None
        resp = client.put(
            f"/api/v1/collections/{col.id}/readme",
            json={"readme": ""},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["readme"] is None


class TestCollectionImages:
    def test_upload_unsupported_type_rejected(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "Imgs")
        assert col is not None
        resp = client.post(
            f"/api/v1/collections/{col.id}/images",
            files={"file": ("evil.svg", b"<svg></svg>", "image/svg+xml")},
            headers=auth_headers,
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "unsupported_image_type"

    def test_upload_empty_file_rejected(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "Imgs2")
        assert col is not None
        resp = client.post(
            f"/api/v1/collections/{col.id}/images",
            files={"file": ("empty.png", b"", "image/png")},
            headers=auth_headers,
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "empty_file"

    def test_upload_oversized_by_declared_size_rejected(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
    ) -> None:
        # Stay under the default max_upload_bytes (so the global body-limit
        # middleware lets it through) but over the 10MB image-specific cap —
        # exercises the endpoint's own declared-size check.
        col = taxonomy.resolve_or_create_collection(db_session, "Imgs6")
        assert col is not None
        resp = client.post(
            f"/api/v1/collections/{col.id}/images",
            files={"file": ("big.png", b"x" * (11 * 1024 * 1024), "image/png")},
            headers=auth_headers,
        )
        assert resp.status_code == 413
        assert resp.json()["detail"] == "upload_too_large"

    @pytest.mark.asyncio
    async def test_upload_oversized_without_a_declared_size_rejected(
        self, db_session: Session
    ) -> None:
        # Starlette fills `UploadFile.size` for a multipart part, so over HTTP the
        # declared-size check above always fires first. The second check, after the
        # bytes are buffered, is what protects a caller that supplies no size — and
        # calling the endpoint directly is the only way to reach it.
        col = taxonomy.resolve_or_create_collection(db_session, "Imgs7")
        assert col is not None
        user = build_user(db_session, "image-uploader", superuser=True)
        oversized = UploadFile(
            filename="big.png",
            file=io.BytesIO(b"x" * (11 * 1024 * 1024)),
            size=None,
        )

        with pytest.raises(HTTPException) as raised:
            await taxonomy_router.upload_collection_image(
                collection_id=col.id,
                file=oversized,
                actor=CommandActor.from_user(user),
            )

        assert raised.value.status_code == 413
        assert raised.value.detail == "upload_too_large"

    def test_a_collection_image_round_trips(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
    ) -> None:
        _set_thumb_root(tmp_path / "thumbs")
        col = taxonomy.resolve_or_create_collection(db_session, "Imgs3")
        assert col is not None
        data = b"\x89PNG\r\n\x1a\nfake-png-bytes"
        up = client.post(
            f"/api/v1/collections/{col.id}/images",
            files={"file": ("pic.png", data, "image/png")},
            headers=auth_headers,
        )
        assert up.status_code == 201
        url = up.json()["url"]
        get = client.get(url, headers=auth_headers)
        assert get.status_code == 200
        assert get.content == data

    def test_upload_image_collision_never_overwrites_existing_bytes(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
    ) -> None:
        _set_thumb_root(tmp_path / "thumbs")
        col = taxonomy.resolve_or_create_collection(db_session, "Collision")
        data = b"\x89PNG\r\n\x1a\nincoming"
        name = f"{hashlib.sha256(data).hexdigest()}.png"
        destination = Path(get_backend().collection_image_key(col.id, name))
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b"user-owned")

        response = client.post(
            f"/api/v1/collections/{col.id}/images",
            files={"file": ("pic.png", data, "image/png")},
            headers=auth_headers,
        )

        assert response.status_code == 409
        assert response.json()["detail"] == "storage_destination_exists"
        assert destination.read_bytes() == b"user-owned"

    def test_serve_image_bad_name_404(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "Imgs4")
        assert col is not None
        resp = client.get(
            f"/api/v1/collections/{col.id}/images/not-a-valid-hash.png",
            headers=auth_headers,
        )
        assert resp.status_code == 404

    def test_serve_image_missing_blob_404(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "Imgs5")
        assert col is not None
        name = "a" * 64 + ".png"
        resp = client.get(
            f"/api/v1/collections/{col.id}/images/{name}", headers=auth_headers
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "image_not_found"


class TestDeleteCollection:
    def test_delete_not_found(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        resp = client.delete("/api/v1/collections/999", headers=auth_headers)
        assert resp.status_code == 404

    def test_delete_with_children_blocked(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        parent = taxonomy.resolve_or_create_collection(db_session, "HasKids")
        taxonomy.resolve_or_create_collection(db_session, "HasKids/Kid")
        assert parent is not None
        resp = client.delete(f"/api/v1/collections/{parent.id}", headers=auth_headers)
        assert resp.status_code == 409
        assert resp.json()["detail"] == "collection_has_children"

    def test_delete_with_models_blocked(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "HasModels")
        assert col is not None
        build_model(db_session, name="m", slug="m", hash="b" * 64, collection_id=col.id)
        db_session.commit()
        resp = client.delete(f"/api/v1/collections/{col.id}", headers=auth_headers)
        assert resp.status_code == 409
        assert resp.json()["detail"] == "collection_has_models"

    @pytest.mark.parametrize("sibling_path", ["Parts old", "Spare/Parts/Old"])
    def test_a_recursive_delete_spares_a_collection_with_a_similar_path(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        sibling_path: str,
    ) -> None:
        doomed = taxonomy.resolve_or_create_collection(db_session, "Parts")
        sibling = taxonomy.resolve_or_create_collection(db_session, sibling_path)
        assert doomed is not None and sibling is not None
        model = build_model(db_session, "kept", collection_id=sibling.id)
        document = build_document(db_session, "kept", collection_id=sibling.id)

        resp = client.delete(
            f"/api/v1/collections/{doomed.id}?recursive=true", headers=auth_headers
        )

        assert resp.status_code == 204
        db_session.refresh(sibling)
        db_session.refresh(model)
        db_session.refresh(document)
        assert sibling.deleted_at is None
        assert document.deleted_at is None
        assert model.deleted_at is None
        assert model.collection_id == sibling.id

    def test_a_recursive_delete_trashes_every_descendant(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        parent = taxonomy.resolve_or_create_collection(db_session, "Tree")
        child = taxonomy.resolve_or_create_collection(db_session, "Tree/Branch")
        assert parent is not None and child is not None
        model = build_model(
            db_session, name="leaf", slug="leaf", hash="c" * 64, collection_id=child.id
        )

        resp = client.delete(
            f"/api/v1/collections/{parent.id}?recursive=true", headers=auth_headers
        )
        assert resp.status_code == 204

        db_session.refresh(child)
        db_session.refresh(model)
        assert child.deleted_at is not None
        assert model.deleted_at is not None
        assert model.collection_id is None

    def test_recursive_delete_records_external_source_tombstone(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
    ) -> None:
        parent = taxonomy.resolve_or_create_collection(db_session, "ExternalTree")
        child = taxonomy.resolve_or_create_collection(db_session, "ExternalTree/Branch")
        assert parent is not None and child is not None
        nas = tmp_path / "nas"
        nas.mkdir()
        library = build_external_library(db_session, nas, name="test-nas")
        model = build_model(
            db_session,
            name="external leaf",
            slug="external-leaf",
            hash="a" * 64,
            collection_id=child.id,
        )
        build_file(
            db_session,
            model,
            filename="leaf.stl",
            external=True,
            external_library_id=library.id,
            source_key="leaf.stl",
            path=str(nas / "leaf.stl"),
        )
        db_session.commit()

        response = client.delete(
            f"/api/v1/collections/{parent.id}?recursive=true",
            headers=auth_headers,
        )

        assert response.status_code == 204
        tombstone = db_session.exec(
            select(ExternalLibraryTombstone).where(
                ExternalLibraryTombstone.library_id == library.id,
                ExternalLibraryTombstone.source_key == "leaf.stl",
            )
        ).one()
        assert tombstone.reason == "model_trashed"

    def test_recursive_delete_rejects_multipart_model_without_partial_trash(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        parent = taxonomy.resolve_or_create_collection(db_session, "AssemblyTree")
        child = taxonomy.resolve_or_create_collection(
            db_session, "AssemblyTree/Variant"
        )
        assert parent is not None and child is not None
        model = build_model(
            db_session,
            name="assembly member",
            slug="assembly-member",
            hash="e" * 64,
            collection_id=child.id,
        )
        aggregate = MultipartModel(
            name="Assembly",
            slug="assembly",
            collection_id=child.id,
        )
        db_session.add(aggregate)
        db_session.commit()

        response = client.delete(
            f"/api/v1/collections/{parent.id}?recursive=true",
            headers=auth_headers,
        )

        assert response.status_code == 409
        assert response.json()["detail"] == "collection_has_models"
        db_session.refresh(parent)
        db_session.refresh(child)
        db_session.refresh(model)
        assert parent.deleted_at is None
        assert child.deleted_at is None
        assert model.deleted_at is None
        assert model.collection_id == child.id
        assert db_session.get(MultipartModel, aggregate.id) is not None

    def test_delete_refuses_a_collection_that_holds_a_document(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        # A live document left in a trashed collection is listed nowhere and
        # blocks the collection's purge, so the delete refuses up front.
        manuals = taxonomy.resolve_or_create_collection(db_session, "Manuals")
        assert manuals is not None
        document = build_document(db_session, collection_id=manuals.id)
        db_session.commit()

        resp = client.delete(f"/api/v1/collections/{manuals.id}", headers=auth_headers)

        assert resp.status_code == 409
        assert resp.json()["detail"] == "collection_has_documents"
        db_session.refresh(manuals)
        db_session.refresh(document)
        assert manuals.deleted_at is None
        assert document.deleted_at is None

    def test_delete_refuses_a_collection_whose_trashed_child_holds_a_document(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        parent = taxonomy.resolve_or_create_collection(db_session, "Shelf")
        assert parent is not None
        child = build_collection(db_session, "Old", parent=parent, trashed=True)
        build_document(db_session, collection_id=child.id)
        db_session.commit()

        resp = client.delete(f"/api/v1/collections/{parent.id}", headers=auth_headers)

        assert resp.status_code == 409
        assert resp.json()["detail"] == "collection_has_documents"

    def test_delete_ignores_a_trashed_document(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        manuals = taxonomy.resolve_or_create_collection(db_session, "Binned")
        assert manuals is not None
        build_document(db_session, collection_id=manuals.id, trashed=True)
        db_session.commit()

        resp = client.delete(f"/api/v1/collections/{manuals.id}", headers=auth_headers)

        assert resp.status_code == 204

    def test_a_recursive_delete_trashes_a_document_in_the_tree(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        parent = taxonomy.resolve_or_create_collection(db_session, "Docs")
        child = taxonomy.resolve_or_create_collection(db_session, "Docs/Guides")
        assert parent is not None and child is not None
        document = build_document(db_session, collection_id=child.id)
        db_session.commit()

        resp = client.delete(
            f"/api/v1/collections/{parent.id}?recursive=true", headers=auth_headers
        )

        assert resp.status_code == 204
        db_session.refresh(document)
        assert document.deleted_at is not None

    def test_a_recursive_delete_restores_its_documents_to_the_library_root(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        parent = taxonomy.resolve_or_create_collection(db_session, "Papers")
        assert parent is not None
        document = build_document(db_session, collection_id=parent.id)
        db_session.commit()

        client.delete(
            f"/api/v1/collections/{parent.id}?recursive=true", headers=auth_headers
        )

        db_session.refresh(document)
        assert document.collection_id is None

    def test_a_recursive_delete_lists_its_documents_in_the_document_trash(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        parent = taxonomy.resolve_or_create_collection(db_session, "Leaflets")
        assert parent is not None
        document = build_document(db_session, collection_id=parent.id)
        db_session.commit()
        document_id = document.id

        client.delete(
            f"/api/v1/collections/{parent.id}?recursive=true", headers=auth_headers
        )

        trash = client.get("/api/v1/documents/trash", headers=auth_headers)
        assert [item["id"] for item in trash.json()] == [document_id]

    def test_a_recursive_delete_leaves_its_documents_out_of_the_document_list(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        parent = taxonomy.resolve_or_create_collection(db_session, "Brochures")
        assert parent is not None
        build_document(db_session, collection_id=parent.id)
        db_session.commit()

        client.delete(
            f"/api/v1/collections/{parent.id}?recursive=true", headers=auth_headers
        )

        listing = client.get("/api/v1/documents", headers=auth_headers)
        assert listing.json() == []

    def test_delete_leaf_no_children_no_models(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "Empty")
        assert col is not None
        resp = client.delete(f"/api/v1/collections/{col.id}", headers=auth_headers)
        assert resp.status_code == 204


class TestTags:
    def test_list_tags_empty(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        resp = client.get("/api/v1/tags", headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json() == []

    def test_list_tags_with_model_counts(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        (tag,) = taxonomy.resolve_or_create_tags(db_session, ["pla"])
        model = build_model(db_session, name="m", slug="m", hash="d" * 64)
        from app.db.models import ModelTagLink

        db_session.add(ModelTagLink(model_id=model.id, tag_id=tag.id))
        db_session.commit()

        resp = client.get("/api/v1/tags", headers=auth_headers)
        assert resp.status_code == 200
        by_name = {t["name"]: t for t in resp.json()}
        assert by_name["pla"]["model_count"] == 1

    def test_list_tags_non_superuser_no_access(
        self, client: TestClient, db_session: Session
    ) -> None:
        # Tags are a flat, ungated namespace — no-collection-access only zeroes
        # out the per-tag model counts, it doesn't hide the tags themselves.
        taxonomy.resolve_or_create_tags(db_session, ["hidden"])
        user = build_user(db_session, "no-access-2")
        resp = client.get("/api/v1/tags", headers=bearer(user))
        assert resp.status_code == 200
        body = resp.json()
        assert len(body) == 1
        assert body[0]["model_count"] == 0

    def test_list_tags_non_superuser_with_access_sees_counts(
        self, client: TestClient, db_session: Session
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "TaggedCol")
        assert col is not None
        (tag,) = taxonomy.resolve_or_create_tags(db_session, ["scoped"])
        model = build_model(
            db_session, name="tm", slug="tm", hash="a1" * 32, collection_id=col.id
        )
        from app.db.models import ModelTagLink

        db_session.add(ModelTagLink(model_id=model.id, tag_id=tag.id))
        user = build_user(db_session, "scoped-viewer")
        grant_collection_role(db_session, user, col, CollectionRole.VIEW)

        resp = client.get("/api/v1/tags", headers=bearer(user))
        assert resp.status_code == 200
        by_name = {t["name"]: t for t in resp.json()}
        assert by_name["scoped"]["model_count"] == 1

    def test_create_tag_duplicate_conflict(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        client.post("/api/v1/tags", json={"name": "abs"}, headers=auth_headers)
        resp = client.post("/api/v1/tags", json={"name": "abs"}, headers=auth_headers)
        assert resp.status_code == 409
        assert resp.json()["detail"] == "tag_already_exists"

    @pytest.mark.parametrize(
        ("existing", "added"),
        [
            pytest.param("实用", "送人", id="chinese"),
            pytest.param("PLA", "PLA+", id="symbol"),
        ],
    )
    def test_create_tag_beside_one_that_shares_its_slug(
        self, client: TestClient, auth_headers: dict[str, str], existing, added
    ) -> None:
        first = client.post(
            "/api/v1/tags", json={"name": existing}, headers=auth_headers
        ).json()

        response = client.post(
            "/api/v1/tags", json={"name": added}, headers=auth_headers
        )

        assert response.status_code == 201, response.text
        assert response.json()["name"] == added
        assert response.json()["slug"] != first["slug"]

    def test_create_tag_refuses_the_same_name_in_another_case(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        client.post("/api/v1/tags", json={"name": "Игрушки"}, headers=auth_headers)

        response = client.post(
            "/api/v1/tags", json={"name": "игрушки"}, headers=auth_headers
        )

        assert response.status_code == 409, response.text

    def test_delete_tag_not_found(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        resp = client.delete("/api/v1/tags/999", headers=auth_headers)
        assert resp.status_code == 404
        assert resp.json()["detail"] == "tag_not_found"

    def test_delete_tag_removes_links(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        (tag,) = taxonomy.resolve_or_create_tags(db_session, ["removable"])
        model = build_model(db_session, name="m2", slug="m2", hash="e" * 64)
        from app.db.models import ModelTagLink

        db_session.add(ModelTagLink(model_id=model.id, tag_id=tag.id))
        db_session.commit()

        resp = client.delete(f"/api/v1/tags/{tag.id}", headers=auth_headers)
        assert resp.status_code == 204
        db_session.refresh(tag)
        assert tag.deleted_at is not None


class TestCollectionPermissions:
    def test_list_permissions(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "Perms")
        assert col is not None
        user = build_user(db_session, "grantee")
        grant_collection_role(db_session, user, col, CollectionRole.VIEW)
        resp = client.get(
            f"/api/v1/collections/{col.id}/permissions", headers=auth_headers
        )
        assert resp.status_code == 200
        assert len(resp.json()) == 1
        assert resp.json()[0]["username"] == "grantee"

    def test_upsert_permission_creates_then_updates(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "Perms2")
        assert col is not None
        target = build_user(db_session, "target")
        resp = client.put(
            f"/api/v1/collections/{col.id}/permissions/{target.id}",
            json={"role": "view"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["role"] == "view"

        resp2 = client.put(
            f"/api/v1/collections/{col.id}/permissions/{target.id}",
            json={"role": "edit"},
            headers=auth_headers,
        )
        assert resp2.status_code == 200
        assert resp2.json()["role"] == "edit"

    def test_upsert_permission_unknown_user_404(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "Perms3")
        assert col is not None
        resp = client.put(
            f"/api/v1/collections/{col.id}/permissions/999",
            json={"role": "view"},
            headers=auth_headers,
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "user_not_found"

    def test_delete_permission_not_found(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "Perms4")
        assert col is not None
        target = build_user(db_session, "no-grant")
        resp = client.delete(
            f"/api/v1/collections/{col.id}/permissions/{target.id}",
            headers=auth_headers,
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "permission_not_found"

    def test_delete_permission_success(
        self, client: TestClient, db_session: Session, auth_headers: dict[str, str]
    ) -> None:
        col = taxonomy.resolve_or_create_collection(db_session, "Perms5")
        assert col is not None
        target = build_user(db_session, "revoke-me")
        grant_collection_role(db_session, target, col, CollectionRole.VIEW)
        resp = client.delete(
            f"/api/v1/collections/{col.id}/permissions/{target.id}",
            headers=auth_headers,
        )
        assert resp.status_code == 204

    def test_upload_rolls_back_the_written_image_when_the_commit_fails(
        self, client: TestClient, db_session: Session, auth_headers, monkeypatch
    ) -> None:
        """Bytes with no row pointing at them are bytes nothing will ever delete."""
        import io

        from PIL import Image

        from app.api.v1 import taxonomy as taxonomy_api

        col = taxonomy.resolve_or_create_collection(db_session, "Rollback imgs")
        assert col is not None
        db_session.commit()
        collection_id = col.id
        db_session.close()
        image = io.BytesIO()
        Image.new("RGB", (8, 8), "navy").save(image, format="PNG")
        rolled_back: list[object] = []

        real_commit = Session.commit
        commits = 0

        def failing_commit(session: Session) -> None:
            nonlocal commits
            commits += 1
            if commits == 3:
                raise RuntimeError("ownership ledger unavailable")
            real_commit(session)

        monkeypatch.setattr(taxonomy_api.Session, "commit", failing_commit)
        monkeypatch.setattr(
            get_backend(),
            "rollback_create",
            lambda receipt: rolled_back.append(receipt),
        )

        with pytest.raises(RuntimeError, match="ownership ledger unavailable"):
            client.post(
                f"/api/v1/collections/{collection_id}/images",
                headers=auth_headers,
                files={"file": ("cover.png", image.getvalue(), "image/png")},
            )

        assert len(rolled_back) == 1
