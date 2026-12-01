"""Collection sharing supports scoped grants and a single write for the full library."""

from app.core.time import utcnow
from app.db.models import CollectionRole
from app.modules.identity import rbac
from tests.factories.library_scale import build_library_at_scale


class TestUpsertCollectionPermission:
    def test_grant_can_exclude_descendants(
        self, client, db_session, auth_headers, make_collection, make_user, headers_for
    ):
        parent = make_collection("Projects")
        child = make_collection("Parts", parent=parent)
        target = make_user()

        response = client.put(
            f"/api/v1/collections/{parent.id}/permissions/{target.id}",
            json={"role": "edit", "include_descendants": False},
            headers=auth_headers,
        )

        assert response.status_code == 200
        assert response.json()["include_descendants"] is False
        assert rbac.effective_collection_role(db_session, target, child.id) is None
        assert rbac.effective_roles_for_user_collection_pairs(
            db_session, [target.id], [parent.id, child.id]
        ) == {(target.id, parent.id): CollectionRole.EDIT}
        listed = client.get("/api/v1/collections/search", headers=headers_for(target))
        assert {row["id"] for row in listed.json()["items"]} == {parent.id}

    def test_recursive_grant_reaches_descendants(
        self, client, db_session, auth_headers, make_collection, make_user, headers_for
    ):
        parent = make_collection("Projects")
        child = make_collection("Parts", parent=parent)
        grandchild = make_collection("Brackets", parent=child)
        target = make_user()
        url = f"/api/v1/collections/{parent.id}/permissions/{target.id}"
        assert client.put(
            url,
            json={"role": "view", "include_descendants": False},
            headers=auth_headers,
        ).is_success

        response = client.put(
            url,
            json={"role": "edit", "include_descendants": True},
            headers=auth_headers,
        )

        assert response.status_code == 200
        assert (
            rbac.effective_collection_role(db_session, target, grandchild.id)
            == CollectionRole.EDIT
        )
        listed = client.get("/api/v1/collections/search", headers=headers_for(target))
        assert {row["id"]: row["effective_role"] for row in listed.json()["items"]} == {
            parent.id: "edit",
            child.id: "edit",
            grandchild.id: "edit",
        }

    def test_role_only_update_preserves_direct_only_scope(
        self, client, auth_headers, make_collection, make_user, grant_role
    ):
        collection = make_collection("Projects")
        target = make_user()
        grant_role(target, collection, include_descendants=False)

        response = client.put(
            f"/api/v1/collections/{collection.id}/permissions/{target.id}",
            json={"role": "edit"},
            headers=auth_headers,
        )

        assert response.status_code == 200
        assert response.json()["include_descendants"] is False


class TestGrantAllCollectionPermissions:
    def test_grant_all_covers_live_trees(
        self, client, auth_headers, make_collection, make_user, headers_for
    ):
        left = make_collection("Projects")
        child = make_collection("Parts", parent=left)
        right = make_collection("Tools")
        trashed = make_collection("Discarded", trashed=True)
        target = make_user()
        url = f"/api/v1/collections/permissions/all/{target.id}"

        response = client.put(url, json={"role": "view"}, headers=auth_headers)

        assert response.status_code == 204
        listed = client.get("/api/v1/collections/search", headers=headers_for(target))
        assert {row["id"] for row in listed.json()["items"]} == {
            left.id,
            child.id,
            right.id,
        }
        assert (
            client.get(
                f"/api/v1/collections/{child.id}/permissions", headers=auth_headers
            ).json()
            == []
        )
        assert (
            client.get(
                f"/api/v1/collections/{trashed.id}/permissions", headers=auth_headers
            ).json()
            == []
        )

    def test_grant_all_updates_existing_root_grants(
        self, client, auth_headers, make_collection, make_user, headers_for
    ):
        root = make_collection("Projects")
        child = make_collection("Parts", parent=root)
        target = make_user()
        assert client.put(
            f"/api/v1/collections/{root.id}/permissions/{target.id}",
            json={"role": "view", "include_descendants": False},
            headers=auth_headers,
        ).is_success

        for _ in range(2):
            response = client.put(
                f"/api/v1/collections/permissions/all/{target.id}",
                json={"role": "edit"},
                headers=auth_headers,
            )
            assert response.status_code == 204

        rows = client.get(
            f"/api/v1/collections/{root.id}/permissions", headers=auth_headers
        ).json()
        assert len(rows) == 1
        assert rows[0]["role"] == "edit"
        assert rows[0]["include_descendants"] is True
        listed = client.get("/api/v1/collections/search", headers=headers_for(target))
        assert {row["id"]: row["effective_role"] for row in listed.json()["items"]} == {
            root.id: "edit",
            child.id: "edit",
        }

    def test_grant_all_requires_sign_in(self, client, make_user):
        target = make_user()
        response = client.put(
            f"/api/v1/collections/permissions/all/{target.id}", json={"role": "view"}
        )
        assert response.status_code == 401

    def test_grant_all_requires_instance_admin(self, client, make_user, headers_for):
        target = make_user()
        response = client.put(
            f"/api/v1/collections/permissions/all/{target.id}",
            json={"role": "view"},
            headers=headers_for(target),
        )
        assert response.status_code == 403

    def test_grant_all_rejects_missing_user(self, client, auth_headers):
        response = client.put(
            "/api/v1/collections/permissions/all/999999",
            json={"role": "view"},
            headers=auth_headers,
        )
        assert response.status_code == 404

    def test_grant_all_requires_write_scope(self, client, make_user, headers_for):
        target = make_user()
        admin = make_user(superuser=True)
        response = client.put(
            f"/api/v1/collections/permissions/all/{target.id}",
            json={"role": "view"},
            headers=headers_for(admin, scope="read"),
        )
        assert response.status_code == 401

    def test_grant_all_rejects_deleted_user(self, client, auth_headers, make_user):
        target = make_user(deleted_at=utcnow())
        response = client.put(
            f"/api/v1/collections/permissions/all/{target.id}",
            json={"role": "view"},
            headers=auth_headers,
        )
        assert response.status_code == 404

    def test_grant_all_supports_large_flat_libraries(
        self, client, db_session, auth_headers, make_user
    ):
        target = make_user()
        library = build_library_at_scale(
            db_session, collections=1_200, models=0, fanout=1_200
        )

        response = client.put(
            f"/api/v1/collections/permissions/all/{target.id}",
            json={"role": "view"},
            headers=auth_headers,
        )

        assert response.status_code == 204
        assert rbac.accessible_collection_ids(db_session, target) == set(
            library.collection_ids
        )

    def test_grant_all_preserves_separate_descendant_roles(
        self, client, db_session, auth_headers, make_collection, make_user, grant_role
    ):
        root = make_collection("Projects")
        child = make_collection("Parts", parent=root)
        target = make_user()
        grant_role(target, child, CollectionRole.EDIT, include_descendants=False)

        response = client.put(
            f"/api/v1/collections/permissions/all/{target.id}",
            json={"role": "view"},
            headers=auth_headers,
        )

        assert response.status_code == 204
        assert (
            rbac.effective_collection_role(db_session, target, child.id)
            == CollectionRole.EDIT
        )

    def test_grant_all_does_not_cover_future_top_level_collections(
        self, client, db_session, auth_headers, make_collection, make_user
    ):
        make_collection("Projects")
        target = make_user()
        response = client.put(
            f"/api/v1/collections/permissions/all/{target.id}",
            json={"role": "view"},
            headers=auth_headers,
        )
        assert response.status_code == 204

        future = make_collection("New projects")

        assert rbac.effective_collection_role(db_session, target, future.id) is None
