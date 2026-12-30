"""Authoritative mixed cards preserve membership, server order and refresh boundaries."""

from datetime import datetime, timedelta, timezone
from functools import partial

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    DesignVersion,
    FileRevisionStatus,
    FileType,
    PrintJobState,
)
from tests.factories import build_design_version, build_file

# Models without a live mesh Artifact expose only their cover.
NO_PREVIEWS = {"kind": "none", "cover_camera": "unknown", "source_images": []}
BROWSE = "/api/v1/models/browse"
TIED = datetime(2026, 1, 1, tzinfo=timezone.utc)


class TestBrowseModels:
    def test_keeps_the_automatic_subtree_scope_on_continuation(
        self, client, auth_headers, make_collection, make_model
    ):
        root = make_collection("Hardware")
        child = make_collection("Brackets", parent=root)
        older = make_model(collection=child, updated_at=TIED)
        newer = make_model(collection=child, updated_at=TIED + timedelta(seconds=1))
        params = {
            "collection": root.path,
            "direct": True,
            "auto_scope": True,
            "limit": 1,
        }

        first = client.get(BROWSE, params=params, headers=auth_headers)
        assert first.status_code == 200, first.text
        page = first.json()
        assert page["effective_direct"] is False
        assert page["total"] == 2
        assert [row["model"]["id"] for row in page["items"]] == [newer.id]

        second = client.get(
            BROWSE,
            params={**params, "cursor": page["next_cursor"]},
            headers=auth_headers,
        )

        assert second.status_code == 200, second.text
        assert second.json()["effective_direct"] is False
        assert [row["model"]["id"] for row in second.json()["items"]] == [older.id]
        assert second.json()["next_cursor"] is None

    def test_prefers_direct_entries_when_automatic_scope_has_a_match(
        self, client, auth_headers, make_collection, make_model
    ):
        root = make_collection("Hardware")
        child = make_collection("Brackets", parent=root)
        direct = make_model(collection=root)
        make_model(collection=child)

        response = client.get(
            BROWSE,
            params={"collection": root.path, "direct": True, "auto_scope": True},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["effective_direct"] is True
        assert [row["model"]["id"] for row in response.json()["items"]] == [direct.id]

    def test_denies_unauthenticated_library_browsing(self, client):
        response = client.get(BROWSE)

        assert response.status_code == 401
        assert "items" not in response.json()

    def test_returns_mixed_cards(
        self, client, auth_headers, make_model, make_multipart_model
    ):
        model = make_model("Part")
        group = make_multipart_model("Set")
        response = client.put(
            f"/api/v1/multipart-models/{group.id}/parts",
            json={"parts": [{"name": "Body", "model_ids": [model.id]}]},
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text

        response = client.get(BROWSE, headers=auth_headers)

        assert response.status_code == 200, response.text
        page = response.json()
        assert {
            (entry["kind"], entry[entry["kind"]]["id"]) for entry in page["items"]
        } == {("model", model.id), ("multipart", group.id)}
        assert page["total"] == 2
        assert isinstance(page["browse_revision"], str)

    def test_returns_only_multipart_sets(
        self, client, auth_headers, make_model, make_multipart_model
    ):
        make_model()
        group = make_multipart_model()

        response = client.get(
            BROWSE, params={"view": "multipart"}, headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert [
            (row["kind"], row["multipart"]["id"]) for row in response.json()["items"]
        ] == [("multipart", group.id)]

    def test_orders_name_ties_by_kind_then_id(
        self, client, auth_headers, make_model, make_multipart_model
    ):
        first = make_model("Same")
        second = make_model("SAME")
        group = make_multipart_model("same")

        response = client.get(
            BROWSE, params={"sort": "name-desc"}, headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert [
            (row["kind"], row[row["kind"]]["id"]) for row in response.json()["items"]
        ] == [("model", first.id), ("model", second.id), ("multipart", group.id)]

    @pytest.mark.parametrize("sort", ["name-asc", "name-desc"])
    def test_continues_across_equal_names(
        self, client, auth_headers, make_model, make_multipart_model, sort
    ):
        first = make_model("Same")
        second = make_model("SAME")
        group = make_multipart_model("same")
        params = {"sort": sort, "limit": 1}

        for kind, expected in (
            ("model", first),
            ("model", second),
            ("multipart", group),
        ):
            response = client.get(BROWSE, params=params, headers=auth_headers)
            assert response.status_code == 200, response.text
            page = response.json()
            [item] = page["items"]
            assert (item["kind"], item[kind]["id"]) == (kind, expected.id)
            assert page["total"] == 3
            params["cursor"] = page["next_cursor"]
            assert bool(params["cursor"]) == (kind != "multipart")

    def test_preserves_unicode_name_order(
        self, client, auth_headers, make_model, make_multipart_model
    ):
        upper = make_model("Éclair")
        lower = make_model("éclair")
        ascii_group = make_multipart_model("Zebra")

        response = client.get(BROWSE, params={"sort": "name-asc"}, headers=auth_headers)

        assert response.status_code == 200, response.text
        assert [row[row["kind"]]["name"] for row in response.json()["items"]] == [
            ascii_group.name,
            upper.name,
            lower.name,
        ]

    def test_continues_after_a_committed_write(self, client, auth_headers, make_model):
        renamed = make_model("B")
        shown = make_model("C")
        rest = make_model("D")
        params = {"limit": 2, "sort": "name-asc"}
        first = client.get(BROWSE, params=params, headers=auth_headers)
        assert first.status_code == 200, first.text
        assert [row["model"]["id"] for row in first.json()["items"]] == [
            renamed.id,
            shown.id,
        ]
        response = client.patch(
            f"/api/v1/models/{renamed.id}", json={"name": "E"}, headers=auth_headers
        )
        assert response.status_code == 200, response.text

        response = client.get(
            BROWSE,
            params={**params, "cursor": first.json()["next_cursor"]},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        page = response.json()
        assert page["browse_revision"] != first.json()["browse_revision"]
        assert [row["model"]["id"] for row in page["items"]] == [rest.id, renamed.id]

    @pytest.mark.parametrize(
        "changed",
        [
            {"view": "multipart"},
            {"sort": "name-asc"},
            {"limit": 2},
            {"q": "First"},
            {"favorites": True},
        ],
        ids=["view", "sort", "limit", "query", "favorites"],
    )
    def test_rejects_rebound_cursor(self, client, auth_headers, make_model, changed):
        make_model("First")
        make_model("Second")
        first = client.get(BROWSE, params={"limit": 1}, headers=auth_headers)
        assert first.status_code == 200, first.text

        response = client.get(
            BROWSE,
            params={"limit": 1, "cursor": first.json()["next_cursor"], **changed},
            headers=auth_headers,
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "browse_cursor_invalid"

    @pytest.mark.parametrize(
        "cursor", ["bad", "e30=.bad", "!"], ids=["malformed", "unsigned", "alphabet"]
    )
    def test_rejects_tampered_cursor(self, client, auth_headers, cursor):
        response = client.get(BROWSE, params={"cursor": cursor}, headers=auth_headers)

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "browse_cursor_invalid"

    def test_excludes_trashed_models(self, client, auth_headers, make_model):
        make_model(trashed=True)

        response = client.get(BROWSE, headers=auth_headers)

        assert response.status_code == 200, response.text
        assert response.json()["items"] == []

    def test_excludes_trashed_collections(
        self, client, auth_headers, make_collection, make_model, make_multipart_model
    ):
        folder = make_collection("Trash", trashed=True)
        make_model(collection=folder)
        make_multipart_model(collection=folder)

        response = client.get(BROWSE, headers=auth_headers)

        assert response.status_code == 200, response.text
        assert response.json()["items"] == []

    def test_excludes_unreadable_entries(
        self,
        client,
        make_user,
        headers_for,
        make_collection,
        make_model,
        make_multipart_model,
    ):
        user = make_user()
        private = make_collection("Private")
        make_model(collection=private)
        make_multipart_model(collection=private)

        response = client.get(BROWSE, headers=headers_for(user))

        assert response.status_code == 200, response.text
        assert response.json()["items"] == []
        assert response.json()["total"] == 0

    def test_filters_groups_by_matching_member(
        self, client, auth_headers, make_model, make_file, make_multipart_model
    ):
        member = make_model()
        make_file(member, file_type=FileType.GCODE)
        group = make_multipart_model()
        response = client.put(
            f"/api/v1/multipart-models/{group.id}/parts",
            json={"parts": [{"name": "Body", "model_ids": [member.id]}]},
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text

        response = client.get(
            BROWSE,
            params={"view": "multipart", "file_type": "gcode"},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert [row["multipart"]["id"] for row in response.json()["items"]] == [
            group.id
        ]

    def test_preserves_cursor_after_rollback(
        self, client, auth_headers, make_model, db_session
    ):
        model = make_model("First")
        make_model("Second")
        first = client.get(BROWSE, params={"limit": 1}, headers=auth_headers)
        assert first.status_code == 200, first.text
        db_session.execute(
            text("UPDATE models SET name='Uncommitted' WHERE id=:id"), {"id": model.id}
        )
        db_session.rollback()

        response = client.get(
            BROWSE,
            params={"limit": 1, "cursor": first.json()["next_cursor"]},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text

    @pytest.mark.parametrize(
        "params",
        [{"view": "organized"}, {"limit": 0}, {"limit": 101}, {"cursor": "x" * 4097}],
        ids=["retired-view", "zero", "overflow", "oversized-cursor"],
    )
    def test_rejects_invalid_query_boundaries(self, client, auth_headers, params):
        response = client.get(BROWSE, params=params, headers=auth_headers)

        assert response.status_code == 422, response.text

    @pytest.mark.parametrize(
        "sort, names",
        [
            ("date-asc", ["Old", "Middle", "New"]),
            ("date-desc", ["New", "Middle", "Old"]),
        ],
        ids=["ascending", "descending"],
    )
    def test_globally_orders_dates(
        self, client, auth_headers, make_model, make_multipart_model, sort, names
    ):
        make_model("Old", updated_at=datetime(2025, 1, 1))
        make_multipart_model("Middle", updated_at=datetime(2025, 6, 1))
        make_model("New", updated_at=datetime(2026, 1, 1))

        response = client.get(BROWSE, params={"sort": sort}, headers=auth_headers)

        assert response.status_code == 200, response.text
        assert [row[row["kind"]]["name"] for row in response.json()["items"]] == names

    @pytest.mark.parametrize(
        "sort",
        ["success-desc", "printed-desc", "duration-asc", "filament-asc", "cost-asc"],
        ids=["success", "printed", "duration", "filament", "cost"],
    )
    def test_places_group_metric_nulls_last(
        self, client, auth_headers, make_model, make_multipart_model, sort, db_session
    ):
        from tests.factories import build_file, build_print_job

        model = make_model("Known duration")
        artifact = build_file(
            db_session,
            model,
            file_type=FileType.GCODE,
            metadata={"estimated_time_s": 100, "filament_weight_g": 10},
        )
        build_print_job(
            db_session,
            artifact,
            state=PrintJobState.COMPLETED,
            actual_duration_s=100,
            finished_at=TIED,
            cost=5,
        )
        group = make_multipart_model("Set")

        response = client.get(BROWSE, params={"sort": sort}, headers=auth_headers)

        assert response.status_code == 200, response.text
        assert [
            (row["kind"], row[row["kind"]]["id"]) for row in response.json()["items"]
        ] == [("model", model.id), ("multipart", group.id)]

    def test_pages_without_duplicates(
        self, client, auth_headers, make_model, make_multipart_model
    ):
        model = make_model("A")
        group = make_multipart_model("B")
        first = client.get(
            BROWSE, params={"sort": "name-asc", "limit": 1}, headers=auth_headers
        )
        assert first.status_code == 200, first.text

        second = client.get(
            BROWSE,
            params={
                "sort": "name-asc",
                "limit": 1,
                "cursor": first.json()["next_cursor"],
            },
            headers=auth_headers,
        )

        assert second.status_code == 200, second.text
        assert first.json()["items"][0]["model"]["id"] == model.id
        assert second.json()["items"][0]["multipart"]["id"] == group.id
        assert second.json()["next_cursor"] is None
        assert second.json()["total"] == 2

    def test_returns_empty_final_page(self, client, auth_headers):
        response = client.get(BROWSE, headers=auth_headers)

        assert response.status_code == 200, response.text
        assert response.json()["items"] == []
        assert response.json()["total"] == 0
        assert response.json()["next_cursor"] is None

    @pytest.mark.parametrize(
        "direct, count", [(False, 2), (True, 1)], ids=["descendants", "direct"]
    )
    def test_filters_collection_before_pagination(
        self,
        client,
        auth_headers,
        make_collection,
        make_model,
        make_multipart_model,
        direct,
        count,
    ):
        folder = make_collection("Folder")
        child = make_collection("Child", parent=folder)
        make_model("Other")
        make_model("Child", collection=child)
        make_multipart_model("Folder", collection=folder)

        response = client.get(
            BROWSE,
            params={"collection": folder.path, "direct": direct, "limit": 1},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["total"] == count
        assert len(response.json()["items"]) == 1

    def test_filters_own_group_tags(
        self, client, auth_headers, make_model, make_multipart_model
    ):
        member = make_model()
        group = make_multipart_model()
        assert (
            client.patch(
                f"/api/v1/models/{member.id}",
                headers=auth_headers,
                json={"tags": ["member"]},
            ).status_code
            == 200
        )
        assert (
            client.put(
                f"/api/v1/multipart-models/{group.id}/parts",
                headers=auth_headers,
                json={"parts": [{"name": "Body", "model_ids": [member.id]}]},
            ).status_code
            == 200
        )
        assert (
            client.put(
                f"/api/v1/multipart-models/{group.id}/tags",
                headers=auth_headers,
                json={"tags": ["set"]},
            ).status_code
            == 200
        )

        response = client.get(
            BROWSE, params={"view": "multipart", "tag": "set"}, headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert [row["multipart"]["id"] for row in response.json()["items"]] == [
            group.id
        ]
        assert (
            client.get(
                BROWSE,
                params={"view": "multipart", "tag": "member"},
                headers=auth_headers,
            ).json()["items"]
            == []
        )

    @pytest.mark.parametrize("query", ["Workshop Quartz", "workshop-quartz", "QUARTZ"])
    def test_searches_direct_multipart_tags(
        self,
        client,
        auth_headers,
        make_multipart_model,
        make_tag,
        tag_multipart_model,
        query,
    ):
        group = make_multipart_model("Assembly")
        other = make_multipart_model("Unrelated assembly")
        tag_multipart_model(group, make_tag("Workshop Quartz"))
        tag_multipart_model(other, make_tag("Unrelated"))

        response = client.get(BROWSE, params={"q": query}, headers=auth_headers)

        assert response.status_code == 200, response.text
        assert [row["multipart"]["id"] for row in response.json()["items"]] == [
            group.id
        ]

    @pytest.mark.parametrize("query", ["корпус", "ЧЕРНОВИК", "мастерская"])
    def test_searches_multipart_text_outside_ascii(
        self,
        client,
        auth_headers,
        make_multipart_model,
        make_tag,
        tag_multipart_model,
        query,
    ):
        group = make_multipart_model("Корпус робота", description="Черновик")
        tag_multipart_model(group, make_tag("Мастерская"))
        make_multipart_model("Крышка")

        response = client.get(
            BROWSE, params={"view": "multipart", "q": query}, headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert [row["multipart"]["id"] for row in response.json()["items"]] == [
            group.id
        ]

    def test_filters_group_favorites(self, client, auth_headers, make_multipart_model):
        group = make_multipart_model()
        make_multipart_model()
        starred = client.put(
            f"/api/v1/multipart-models/{group.id}/star", headers=auth_headers
        )
        assert starred.status_code == 200, starred.text

        response = client.get(BROWSE, params={"favorites": True}, headers=auth_headers)

        assert response.status_code == 200, response.text
        assert [row["multipart"]["id"] for row in response.json()["items"]] == [
            group.id
        ]

    @pytest.mark.parametrize(
        "query",
        ["Dragon", "protective", "%_"],
        ids=["name", "description", "literal-wildcard"],
    )
    def test_filters_group_text(
        self, client, auth_headers, make_multipart_model, query
    ):
        group = make_multipart_model("Dragon %_", description="protective case")
        make_multipart_model("Other")

        response = client.get(
            BROWSE, params={"view": "multipart", "q": query}, headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert [row["multipart"]["id"] for row in response.json()["items"]] == [
            group.id
        ]

    def test_excludes_unreadable_member_matches(
        self,
        client,
        auth_headers,
        make_user,
        headers_for,
        make_collection,
        make_model,
        make_file,
        make_multipart_model,
        grant_role,
    ):
        user = make_user()
        visible = make_collection("Visible")
        private = make_collection("Private")
        grant_role(user, visible, CollectionRole.VIEW)
        member = make_model(collection=private)
        make_file(member, file_type=FileType.GCODE)
        group = make_multipart_model(collection=visible)
        assert (
            client.put(
                f"/api/v1/multipart-models/{group.id}/parts",
                headers=auth_headers,
                json={"parts": [{"name": "Body", "model_ids": [member.id]}]},
            ).status_code
            == 200
        )

        response = client.get(
            BROWSE,
            params={"view": "multipart", "file_type": "gcode"},
            headers=headers_for(user),
        )

        assert response.status_code == 200, response.text
        assert response.json()["items"] == []

    def test_denies_printer_filters_to_members(self, client, make_user, headers_for):
        user = make_user()

        response = client.get(
            BROWSE, params={"printer_id": 1}, headers=headers_for(user)
        )

        assert response.status_code == 403, response.text

    def test_rejects_cursor_for_different_caller(
        self, client, auth_headers, make_user, headers_for, make_model
    ):
        user = make_user(superuser=True)
        make_model()
        make_model()
        first = client.get(BROWSE, params={"limit": 1}, headers=auth_headers)
        assert first.status_code == 200, first.text

        response = client.get(
            BROWSE,
            params={"limit": 1, "cursor": first.json()["next_cursor"]},
            headers=headers_for(user),
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "browse_cursor_invalid"

    def test_excludes_trashed_pinned_member_matches(
        self, client, auth_headers, make_model, make_multipart_model, db_session
    ):
        from tests.factories import build_file

        member = make_model()
        build_file(db_session, member, file_type=FileType.GCODE)
        pinned = build_file(db_session, member, file_type=FileType.STL, trashed=True)
        group = make_multipart_model()
        composed = client.put(
            f"/api/v1/multipart-models/{group.id}/parts",
            headers=auth_headers,
            json={"parts": [{"name": "Body", "model_ids": [member.id]}]},
        )
        assert composed.status_code == 200, composed.text
        db_session.execute(
            text(
                "UPDATE multipart_model_choices SET source_file_id=:file WHERE multipart_model_id=:group"
            ),
            {"file": pinned.id, "group": group.id},
        )
        db_session.commit()

        response = client.get(
            BROWSE,
            params={"view": "multipart", "file_type": "gcode"},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["items"] == []


class TestBrowseRevision:
    def test_returns_authoritative_revision(self, client, auth_headers, make_model):
        make_model()
        page = client.get(BROWSE, headers=auth_headers)
        assert page.status_code == 200, page.text

        response = client.get(BROWSE + "/revision", headers=auth_headers)

        assert response.status_code == 200, response.text
        epoch = page.json()["browse_revision"].split(":")[0]
        assert response.json() == {
            "browse_revision": page.json()["browse_revision"],
            "authorization_revision": page.json()["authorization_revision"],
            # Nothing measured yet; an unfiltered page does not bind it.
            "geometry_revision": f"{epoch}:0",
        }
        assert page.json()["geometry_revision"] is None

    def test_requires_authentication(self, client):
        response = client.get(BROWSE + "/revision")

        assert response.status_code == 401, response.text

    def test_permits_restricted_reader(self, client, make_user, headers_for):
        user = make_user()

        response = client.get(BROWSE + "/revision", headers=headers_for(user))

        assert response.status_code == 200, response.text
        assert set(response.json()) == {
            "browse_revision",
            "authorization_revision",
            "geometry_revision",
        }


class TestBrowseAccessRevision:
    def test_detects_inherited_permission_revocation(
        self,
        client,
        headers_for,
        make_user,
        make_collection,
        make_model,
        grant_role,
        db_session,
    ):
        user = make_user()
        root = make_collection("Root")
        child = make_collection("Child", parent=root)
        make_model(collection=child)
        grant_role(user, root, CollectionRole.VIEW)
        before = client.get(BROWSE, headers=headers_for(user))
        assert before.status_code == 200, before.text
        assert before.json()["total"] == 1
        db_session.execute(
            text("DELETE FROM collection_permissions WHERE user_id=:id"),
            {"id": user.id},
        )
        db_session.commit()

        checked = client.get(BROWSE + "/revision", headers=headers_for(user))

        assert checked.status_code == 200, checked.text
        assert (
            checked.json()["authorization_revision"]
            != before.json()["authorization_revision"]
        )
        assert client.get(BROWSE, headers=headers_for(user)).json()["items"] == []

    @pytest.mark.parametrize(
        "statement",
        [
            "UPDATE users SET is_active=0 WHERE id=:id",
            "UPDATE users SET auth_version=auth_version+1 WHERE id=:id",
        ],
        ids=["account-disabled", "sessions-revoked"],
    )
    def test_rejects_revoked_caller(
        self, client, headers_for, make_user, db_session, statement
    ):
        user = make_user()
        headers = headers_for(user)
        db_session.execute(text(statement), {"id": user.id})
        db_session.commit()

        checked = client.get(BROWSE + "/revision", headers=headers)

        assert checked.status_code == 401, checked.text

    def test_keeps_access_revision_for_routine_metadata(
        self, client, auth_headers, make_model
    ):
        model = make_model()
        before = client.get(BROWSE + "/revision", headers=auth_headers).json()
        edited = client.patch(
            f"/api/v1/models/{model.id}",
            headers=auth_headers,
            json={"name": "New name"},
        )
        assert edited.status_code == 200, edited.text

        checked = client.get(BROWSE + "/revision", headers=auth_headers)

        assert checked.status_code == 200, checked.text
        assert checked.json()["browse_revision"] != before["browse_revision"]
        assert (
            checked.json()["authorization_revision"] == before["authorization_revision"]
        )

    def test_detects_collection_move(
        self, client, auth_headers, make_model, make_collection
    ):
        model = make_model()
        folder = make_collection("Private")
        before = client.get(BROWSE + "/revision", headers=auth_headers).json()
        edited = client.patch(
            f"/api/v1/models/{model.id}",
            headers=auth_headers,
            json={"collection": folder.path},
        )
        assert edited.status_code == 200, edited.text

        checked = client.get(BROWSE + "/revision", headers=auth_headers)

        assert (
            checked.json()["authorization_revision"] != before["authorization_revision"]
        )

    def test_rolls_back_access_revision(
        self, client, auth_headers, make_collection, db_session
    ):
        folder = make_collection("Folder")
        before = client.get(BROWSE + "/revision", headers=auth_headers).json()
        db_session.execute(
            text("UPDATE collections SET path='new-path' WHERE id=:id"),
            {"id": folder.id},
        )
        db_session.rollback()

        checked = client.get(BROWSE + "/revision", headers=auth_headers)

        assert checked.json() == before


class TestCollectionPreview:
    def test_returns_four_current_covers_in_browse_order(
        self, client, auth_headers, make_collection, make_model, make_multipart_model
    ):
        folder = make_collection("Hardware")
        child = make_collection("Brackets", parent=folder)
        cover = "https://example.test/cover.webp"
        group = make_multipart_model(
            collection=folder,
            updated_at=TIED + timedelta(seconds=5),
            cover_image_url=cover,
        )
        latest = make_model(
            collection=child,
            updated_at=TIED + timedelta(seconds=4),
            thumbnail_path="123.png",
        )
        middle = make_model(collection=folder, updated_at=TIED + timedelta(seconds=3))
        last = make_model(collection=folder, updated_at=TIED + timedelta(seconds=2))
        make_model(collection=folder, updated_at=TIED + timedelta(seconds=1))
        make_model(
            collection=folder, updated_at=TIED + timedelta(seconds=6), trashed=True
        )

        response = client.get(
            BROWSE + "/collection-preview",
            params={"collection": folder.path},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["items"] == [
            {"kind": "multipart", "id": group.id, "thumbnail_url": cover},
            {
                "kind": "model",
                "id": latest.id,
                "thumbnail_url": "/api/v1/files/123/thumbnail",
            },
            {"kind": "model", "id": middle.id, "thumbnail_url": None},
            {"kind": "model", "id": last.id, "thumbnail_url": None},
        ]
        revision = client.get(BROWSE + "/revision", headers=auth_headers).json()
        assert (
            response.json()["authorization_revision"]
            == revision["authorization_revision"]
        )

    def test_previews_a_collection_nested_past_the_filter_limit(
        self, app, auth_headers, make_collection, make_model
    ):
        folder = None
        for name in "abcde":
            folder = make_collection(name * 120, parent=folder)
        model = make_model(collection=folder)
        assert len(folder.path) > 512

        response = TestClient(app, raise_server_exceptions=False).get(
            BROWSE + "/collection-preview",
            params={"collection": folder.path},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert [item["id"] for item in response.json()["items"]] == [model.id]

    @pytest.mark.parametrize("route", ["", "/collection-preview"])
    def test_reads_every_collection_path_the_library_can_hold(
        self, client, auth_headers, route
    ):
        longest = client.get(
            BROWSE + route, params={"collection": "p" * 2048}, headers=auth_headers
        )
        longer = client.get(
            BROWSE + route, params={"collection": "p" * 2049}, headers=auth_headers
        )

        assert (longest.status_code, longer.status_code) == (200, 422)

    def test_previews_multipart_without_visible_member_models(
        self,
        client,
        make_user,
        headers_for,
        make_collection,
        make_model,
        make_multipart_model,
        grant_role,
    ):
        user = make_user()
        root = make_collection("Catalog")
        allowed = make_collection("Allowed", parent=root)
        hidden = make_collection("Hidden", parent=root)
        make_model(collection=hidden)
        group = make_multipart_model(collection=allowed)
        grant_role(user, allowed, CollectionRole.VIEW)

        response = client.get(
            BROWSE + "/collection-preview",
            params={"collection": root.path},
            headers=headers_for(user),
        )

        assert response.status_code == 200, response.text
        assert response.json()["items"] == [
            {"kind": "multipart", "id": group.id, "thumbnail_url": None},
        ]


class TestBrowseCardRevisions:
    @pytest.fixture
    def make_file(self, db_session):
        """The shared factory: its recommendation demotes the previous one."""
        return partial(build_file, db_session)

    def read(self, client, headers, *models):
        response = client.get(
            BROWSE + "/card-revisions",
            params=[("model_id", getattr(model, "id", model)) for model in models],
            headers=headers,
        )
        assert response.status_code == 200, response.text
        return response.json()["items"]

    def test_describes_the_revision_each_card_shows(
        self, client, auth_headers, make_model, make_file
    ):
        first, second = make_model(), make_model()
        make_file(first, filename="mesh.stl")
        make_file(first, filename="draft.gcode")
        fine = make_file(
            first,
            filename="fine.gcode",
            recommended=True,
            revision_label="Fine",
            status=FileRevisionStatus.KNOWN_GOOD,
        )
        make_file(first, filename="later.gcode")
        other = make_file(second, filename="only.gcode", recommended=True)

        items = self.read(client, auth_headers, second, first, second)

        assert items == [
            {
                "model_id": second.id,
                "file_id": other.id,
                "original_filename": "only.gcode",
                "revision_number": 1,
                "revision_label": None,
                "revision_status": None,
                "is_recommended": True,
                "outcomes": [],
            },
            {
                "model_id": first.id,
                "file_id": fine.id,
                "original_filename": "fine.gcode",
                "revision_number": 2,
                "revision_label": "Fine",
                "revision_status": "known_good",
                "is_recommended": True,
                "outcomes": [],
            },
        ]

    def test_agrees_with_the_model_detail(
        self, client, auth_headers, make_model, make_file
    ):
        model = make_model()
        make_file(model, filename="a.gcode")
        make_file(model, filename="gone.gcode", trashed=True)
        make_file(model, filename="c.gcode", recommended=True)
        make_file(model, filename="d.gcode")

        [card] = self.read(client, auth_headers, model)

        detail = client.get(f"/api/v1/models/{model.id}", headers=auth_headers).json()
        [shown] = [row for row in detail["files"] if row["is_recommended"]]
        assert card["file_id"] == shown["id"]
        assert card["revision_number"] == shown["gcode_revision_number"]

    def test_shows_only_the_active_design_versions_revisions(
        self, client, db_session, auth_headers, make_model, make_file
    ):
        model = make_model()
        make_file(model, filename="v1-draft.gcode")
        shown = make_file(model, filename="v1-fine.gcode", recommended=True)
        v1 = db_session.get(DesignVersion, model.active_design_version_id)
        v2 = build_design_version(db_session, model, parents=(v1,))
        make_file(model, filename="v2.gcode", recommended=True, design_version=v2)
        inactive_only = make_model()
        make_file(inactive_only, filename="mesh.stl")
        base = db_session.get(DesignVersion, inactive_only.active_design_version_id)
        later = build_design_version(db_session, inactive_only, parents=(base,))
        make_file(inactive_only, filename="later.gcode", design_version=later)

        items = self.read(client, auth_headers, model, inactive_only)

        assert [(card["file_id"], card["revision_number"]) for card in items] == [
            (shown.id, 2)
        ]

    def test_falls_back_to_the_newest_revision_without_a_recommendation(
        self, client, auth_headers, make_model, make_file
    ):
        model = make_model()
        make_file(model, filename="old.gcode")
        newest = make_file(model, filename="new.gcode")
        make_file(model, filename="gone.gcode", recommended=True, trashed=True)

        [card] = self.read(client, auth_headers, model)

        assert card["file_id"] == newest.id
        assert card["revision_number"] == 2
        assert card["is_recommended"] is False

    def test_leaves_out_a_model_without_live_gcode(
        self, client, auth_headers, make_model, make_file
    ):
        mesh_only, trashed_revision = make_model(), make_model()
        make_file(mesh_only, filename="mesh.stl")
        make_file(trashed_revision, filename="gone.gcode", trashed=True)

        assert self.read(client, auth_headers, mesh_only, trashed_revision) == []

    def test_counts_every_print_of_the_shown_revision(
        self,
        client,
        auth_headers,
        make_model,
        make_file,
        make_printer,
        make_print_job,
    ):
        """The Model's 50 newest prints are of another revision; the card says so."""
        model = make_model()
        shown = make_file(model, filename="shown.gcode", recommended=True)
        other = make_file(model, filename="other.gcode")
        workshop, garage = make_printer("Workshop"), make_printer("Garage")
        for minute in range(3):
            make_print_job(
                shown,
                printer=workshop,
                state=PrintJobState.COMPLETED,
                created_at=TIED + timedelta(minutes=minute),
            )
        make_print_job(
            shown,
            printer=garage,
            state=PrintJobState.FAILED,
            created_at=TIED + timedelta(minutes=9),
        )
        make_print_job(
            shown, printer=garage, state=PrintJobState.FAILED, deleted_at=TIED
        )
        for minute in range(51):
            make_print_job(
                other,
                printer=garage,
                state=PrintJobState.CANCELLED,
                created_at=TIED + timedelta(days=1, minutes=minute),
            )

        [card] = self.read(client, auth_headers, model)

        assert card["file_id"] == shown.id
        assert card["outcomes"] == [
            {"state": "failed", "printer_name": "Garage", "count": 1},
            {"state": "completed", "printer_name": "Workshop", "count": 3},
        ]

    @pytest.mark.parametrize(
        ("recorded", "expected"),
        [("Sold printer", "Sold printer"), ("", "Unknown printer")],
    )
    def test_names_a_removed_printer_as_the_print_history_does(
        self,
        client,
        auth_headers,
        make_model,
        make_file,
        make_print_job,
        recorded,
        expected,
    ):
        model = make_model()
        file = make_file(model, filename="a.gcode", recommended=True)
        make_print_job(file, state=PrintJobState.COMPLETED, printer_name=recorded)

        [card] = self.read(client, auth_headers, model)

        history = client.get(
            f"/api/v1/models/{model.id}/print-jobs", headers=auth_headers
        ).json()
        assert [row["printer_name"] for row in card["outcomes"]] == [expected]
        assert [row["printer_name"] for row in history] == [expected]

    def test_withholds_outcomes_from_a_member(
        self,
        client,
        make_user,
        headers_for,
        make_collection,
        make_model,
        make_file,
        make_print_job,
        grant_role,
    ):
        user = make_user()
        folder = make_collection("Shared")
        model = make_model(collection=folder)
        file = make_file(model, filename="a.gcode", recommended=True)
        make_print_job(file, state=PrintJobState.FAILED, printer_name="Secret printer")
        grant_role(user, folder, CollectionRole.ADMIN)

        [card] = self.read(client, headers_for(user), model)

        assert card["file_id"] == file.id
        assert card["outcomes"] is None

    def test_never_tells_a_hidden_model_from_a_missing_one(
        self,
        client,
        make_user,
        headers_for,
        make_collection,
        make_model,
        make_file,
        grant_role,
    ):
        user = make_user()
        root = make_collection("Allowed")
        child = make_collection("Child", parent=root)
        hidden = make_collection("Hidden")
        trashed_folder = make_collection("Trashed", trashed=True)
        allowed = make_model(collection=child)
        withheld = [
            make_model(collection=hidden),
            make_model(),
            make_model(collection=child, trashed=True),
            make_model(collection=trashed_folder),
        ]
        for model in [allowed, *withheld]:
            make_file(model, filename="a.gcode", recommended=True)
        grant_role(user, root, CollectionRole.VIEW)

        items = self.read(client, headers_for(user), *withheld, allowed, 999999)

        assert [item["model_id"] for item in items] == [allowed.id]

    def test_superuser_reads_uncollected_models_but_no_trashed_folder(
        self, client, auth_headers, make_collection, make_model, make_file
    ):
        folder = make_collection("Trashed", trashed=True)
        loose, buried = make_model(), make_model(collection=folder)
        for model in (loose, buried):
            make_file(model, filename="a.gcode", recommended=True)

        items = self.read(client, auth_headers, buried, loose)

        assert [item["model_id"] for item in items] == [loose.id]

    @pytest.mark.parametrize("ids", [[], [0], [-1], list(range(1, 102))])
    def test_rejects_invalid_ids(self, client, auth_headers, ids):
        response = client.get(
            BROWSE + "/card-revisions",
            params=[("model_id", model_id) for model_id in ids],
            headers=auth_headers,
        )
        assert response.status_code == 422, response.text

    def test_requires_authentication(self, client):
        response = client.get(BROWSE + "/card-revisions", params={"model_id": 1})
        assert response.status_code == 401, response.text

    @pytest.mark.parametrize("member", [False, True])
    def test_statement_count_does_not_grow_with_the_cards_read(
        self,
        client,
        auth_headers,
        make_user,
        headers_for,
        make_collection,
        make_model,
        make_file,
        make_print_job,
        grant_role,
        sql_statements,
        member,
    ):
        folder = make_collection("Shared")
        headers = auth_headers
        if member:
            user = make_user()
            grant_role(user, folder, CollectionRole.VIEW)
            headers = headers_for(user)
        models = [make_model(collection=folder) for _ in range(100)]
        for model in models:
            file = make_file(model, filename="a.gcode", recommended=True)
            for _ in range(2):
                make_print_job(file, state=PrintJobState.COMPLETED)
        ids = [model.id for model in models]
        self.read(client, headers, ids[0])

        with sql_statements.recording():
            assert len(self.read(client, headers, ids[0])) == 1
        one = sql_statements.count
        with sql_statements.recording():
            assert len(self.read(client, headers, *ids)) == 100

        assert sql_statements.count == one
        assert one <= 12

    def test_a_finished_print_makes_the_displayed_cards_stale(
        self, client, auth_headers, db_session, make_model, make_file, make_print_job
    ):
        """The Library reads its cards again when the browse revision moves."""
        model = make_model()
        file = make_file(model, filename="a.gcode", recommended=True)
        job = make_print_job(
            file,
            state=PrintJobState.PRINTING,
            printer_name="Shop",
            started_at=utcnow(),
        )
        before = client.get(BROWSE + "/revision", headers=auth_headers).json()
        assert self.read(client, auth_headers, model)[0]["outcomes"] == [
            {"state": "printing", "printer_name": "Shop", "count": 1}
        ]

        job.state = PrintJobState.COMPLETED
        db_session.add(job)
        db_session.commit()

        after = client.get(BROWSE + "/revision", headers=auth_headers).json()
        assert after["browse_revision"] != before["browse_revision"]
        assert self.read(client, auth_headers, model)[0]["outcomes"] == [
            {"state": "completed", "printer_name": "Shop", "count": 1}
        ]

    def test_a_recommended_revision_makes_the_displayed_cards_stale(
        self, client, auth_headers, make_model, make_file
    ):
        model = make_model()
        make_file(model, filename="a.gcode", recommended=True)
        second = make_file(model, filename="b.gcode")
        before = client.get(BROWSE + "/revision", headers=auth_headers).json()

        response = client.patch(
            f"/api/v1/models/{model.id}/files/{second.id}/revision",
            json={"is_recommended": True},
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text

        after = client.get(BROWSE + "/revision", headers=auth_headers).json()
        assert after["browse_revision"] != before["browse_revision"]
        assert self.read(client, auth_headers, model)[0]["file_id"] == second.id

    def test_restoring_a_deleted_model_returns_its_card_unchanged(
        self, client, auth_headers, make_model, make_file
    ):
        model = make_model()
        make_file(model, filename="a.gcode", recommended=True)
        shown = self.read(client, auth_headers, model)
        revisions = [client.get(BROWSE + "/revision", headers=auth_headers).json()]

        deleted = client.delete(f"/api/v1/models/{model.id}", headers=auth_headers)
        assert deleted.is_success, deleted.text
        assert self.read(client, auth_headers, model) == []
        revisions.append(client.get(BROWSE + "/revision", headers=auth_headers).json())
        restored = client.post(
            f"/api/v1/models/{model.id}/restore", headers=auth_headers
        )
        assert restored.is_success, restored.text

        assert self.read(client, auth_headers, model) == shown
        revisions.append(client.get(BROWSE + "/revision", headers=auth_headers).json())
        assert len({row["browse_revision"] for row in revisions}) == 3


class TestBrowseThumbnails:
    def test_returns_thumbnails_in_first_occurrence_order(
        self, client, auth_headers, make_model
    ):
        first = make_model()
        second = make_model(thumbnail_path="123.png")
        response = client.get(
            BROWSE + "/thumbnails",
            params=[
                ("model_id", second.id),
                ("model_id", first.id),
                ("model_id", second.id),
            ],
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        assert response.json()["items"] == [
            {
                "model_id": second.id,
                "thumbnail_url": "/api/v1/files/123/thumbnail",
                "previews": {**NO_PREVIEWS, "cover_image_kind": "render"},
                "bounding_box": None,
            },
            {
                "model_id": first.id,
                "thumbnail_url": None,
                "previews": NO_PREVIEWS,
                "bounding_box": None,
            },
        ]
        authority = client.get(BROWSE + "/revision", headers=auth_headers).json()
        assert (
            response.json()["authorization_revision"]
            == authority["authorization_revision"]
        )

    @pytest.mark.parametrize("ids", [[], [0], [-1], list(range(1, 26))])
    def test_rejects_invalid_ids(self, client, auth_headers, ids):
        response = client.get(
            BROWSE + "/thumbnails",
            params=[("model_id", model_id) for model_id in ids],
            headers=auth_headers,
        )
        assert response.status_code == 422, response.text

    def test_requires_authentication(self, client):
        response = client.get(BROWSE + "/thumbnails", params={"model_id": 1})
        assert response.status_code == 401, response.text

    def test_returns_only_visible_live_model_thumbnails(
        self, client, make_user, headers_for, make_collection, make_model, grant_role
    ):
        user = make_user()
        root = make_collection("Allowed")
        child = make_collection("Child", parent=root)
        hidden = make_collection("Hidden")
        trashed_folder = make_collection("Trashed", trashed=True)
        allowed = make_model(collection=child)
        private = make_model(collection=hidden)
        trashed = make_model(collection=child, trashed=True)
        in_trash = make_model(collection=trashed_folder)
        grant_role(user, root, CollectionRole.VIEW)
        response = client.get(
            BROWSE + "/thumbnails",
            params=[
                ("model_id", value)
                for value in [private.id, trashed.id, allowed.id, in_trash.id, 999999]
            ],
            headers=headers_for(user),
        )
        assert response.status_code == 200, response.text
        assert response.json()["items"] == [
            {
                "model_id": allowed.id,
                "thumbnail_url": None,
                "previews": NO_PREVIEWS,
                "bounding_box": None,
            }
        ]

    def test_superuser_omits_models_in_trashed_folders(
        self, client, auth_headers, make_collection, make_model
    ):
        folder = make_collection("Trashed", trashed=True)
        model = make_model(collection=folder)
        response = client.get(
            BROWSE + "/thumbnails", params={"model_id": model.id}, headers=auth_headers
        )
        assert response.status_code == 200, response.text
        assert response.json()["items"] == []

    def test_returns_current_canonical_thumbnail_without_refreshing_page(
        self, client, auth_headers, make_model, make_file, db_session
    ):
        import hashlib

        model = make_model("Original")
        file = make_file(model)
        original = client.get(BROWSE, headers=auth_headers).json()
        path = f"{file.id}-recipe-two.png"
        db_session.execute(
            text(
                "UPDATE models SET thumbnail_file_id=:file, thumbnail_path=:path WHERE id=:id"
            ),
            {"file": file.id, "path": path, "id": model.id},
        )
        db_session.commit()
        response = client.get(
            BROWSE + "/thumbnails", params={"model_id": model.id}, headers=auth_headers
        )
        assert response.status_code == 200, response.text
        version = hashlib.sha256(path.encode()).hexdigest()[:12]
        assert response.json() == {
            "items": [
                {
                    "model_id": model.id,
                    "thumbnail_url": f"/api/v1/files/{file.id}/thumbnail?v={version}",
                    "previews": {**NO_PREVIEWS, "cover_image_kind": "render"},
                    "bounding_box": None,
                }
            ],
            "authorization_revision": original["authorization_revision"],
        }
        assert original["items"][0]["model"]["thumbnail_url"] is None
        # Publishing a thumbnail is read through this endpoint; it must not make
        # the displayed page look stale (browse contract v2).
        assert (
            client.get(BROWSE + "/revision", headers=auth_headers).json()[
                "browse_revision"
            ]
            == original["browse_revision"]
        )
