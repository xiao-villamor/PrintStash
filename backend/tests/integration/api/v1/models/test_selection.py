"""The Library's select-all read, and the batch edits its answer has to support.

A batch edit sends back the edit versions this read returned. They must be the
ones the batch routes accept, or every select-all would end in conflicts, and a
Model changed after the read must still be skipped rather than overwritten.
"""

import pytest

from app.db.models import CollectionRole

SELECTION = "/api/v1/models/browse/selection"


def _versions(page: dict) -> dict[str, dict]:
    return {
        str(model["id"]): {
            "edit_epoch": page["edit_epoch"],
            "edit_version": model["edit_version"],
        }
        for model in page["models"]
    }


class TestBrowseSelection:
    def test_answers_both_kinds_with_labels_named_once(
        self,
        client,
        auth_headers,
        make_collection,
        make_model,
        make_multipart_model,
        make_tag,
        tag_model,
    ):
        folder = make_collection("Hardware")
        steel = make_tag("Steel")
        models = [make_model(name, collection=folder) for name in ("Bolt", "Nut")]
        for model in models:
            tag_model(model, steel)
        group = make_multipart_model("Kit")

        response = client.get(SELECTION, headers=auth_headers)

        assert response.status_code == 200, response.text
        page = response.json()
        assert [
            (model["id"], model["name"], model["collection_id"], model["tag_ids"])
            for model in page["models"]
        ] == [(model.id, model.name, folder.id, [steel.id]) for model in models]
        assert page["multipart"] == [{"id": group.id, "name": "Kit"}]
        assert page["collections"] == [{"id": folder.id, "path": "hardware"}]
        assert page["tags"] == [{"id": steel.id, "name": "Steel"}]
        assert (page["total"], page["next_cursor"]) == (3, None)

    def test_denies_an_unauthenticated_caller(self, client):
        response = client.get(SELECTION)

        assert response.status_code == 401
        assert "models" not in response.json()

    def test_denies_printer_filters_to_members(self, client, make_user, headers_for):
        response = client.get(
            SELECTION, params={"printer_id": 1}, headers=headers_for(make_user())
        )

        assert response.status_code == 403, response.text

    @pytest.mark.parametrize(
        "params",
        [
            {"limit": 0},
            {"limit": 10_001},
            {"cursor": "x" * 4097},
            {"view": "organized"},
            {"in_family": True},
        ],
        ids=["zero", "overflow", "oversized-cursor", "unknown-view", "retired-filter"],
    )
    def test_rejects_invalid_query_boundaries(self, client, auth_headers, params):
        response = client.get(SELECTION, params=params, headers=auth_headers)

        assert response.status_code == 422, response.text

    @pytest.mark.parametrize(
        "changed",
        [{"view": "multipart"}, {"q": "First"}, {"favorites": True}, {"limit": 2}],
        ids=["view", "query", "favorites", "limit"],
    )
    def test_rejects_a_cursor_of_another_view(
        self, client, auth_headers, make_model, changed
    ):
        make_model("First")
        make_model("Second")
        first = client.get(SELECTION, params={"limit": 1}, headers=auth_headers)
        assert first.status_code == 200, first.text

        response = client.get(
            SELECTION,
            params={"limit": 1, "cursor": first.json()["next_cursor"], **changed},
            headers=auth_headers,
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "browse_cursor_invalid"

    def test_reports_an_access_change_as_a_conflict(
        self,
        client,
        auth_headers,
        make_collection,
        make_model,
        make_user,
        grant_role,
    ):
        make_model()
        make_model()
        first = client.get(SELECTION, params={"limit": 1}, headers=auth_headers)
        assert first.status_code == 200, first.text
        grant_role(make_user(), make_collection("Shared"), CollectionRole.VIEW)

        response = client.get(
            SELECTION,
            params={"limit": 1, "cursor": first.json()["next_cursor"]},
            headers=auth_headers,
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "browse_refresh_required"


class TestBatchEditOfASelection:
    def test_accepts_the_selected_versions(
        self, client, auth_headers, make_collection, make_model
    ):
        make_collection("Target")
        models = [make_model(name, edit_version=5) for name in ("A", "B")]
        page = client.get(SELECTION, headers=auth_headers).json()

        response = client.post(
            "/api/v1/models/batch/move",
            json={
                "model_ids": [model.id for model in models],
                "expected_versions": _versions(page),
                "collection": "target",
            },
            headers=auth_headers | {"X-PrintStash-Edit-Contract": "conditional-v1"},
        )

        assert response.status_code == 200, response.text
        assert response.json()["succeeded_ids"] == [model.id for model in models]
        moved = client.get(SELECTION, headers=auth_headers).json()
        assert [folder["path"] for folder in moved["collections"]] == ["target"]

    def test_skips_only_the_model_edited_after_the_selection(
        self, client, auth_headers, make_model
    ):
        edited, untouched = make_model("Edited"), make_model("Untouched")
        page = client.get(SELECTION, headers=auth_headers).json()
        renamed = client.patch(
            f"/api/v1/models/{edited.id}", json={"name": "New"}, headers=auth_headers
        )
        assert renamed.status_code == 200, renamed.text

        response = client.post(
            "/api/v1/models/batch/tags",
            json={
                "model_ids": [edited.id, untouched.id],
                "expected_versions": _versions(page),
                "add": ["Reviewed"],
            },
            headers=auth_headers | {"X-PrintStash-Edit-Contract": "conditional-v1"},
        )

        assert response.status_code == 200, response.text
        assert response.json()["succeeded_ids"] == [untouched.id]
        assert [row["model_id"] for row in response.json()["failed"]] == [edited.id]

    def test_grants_no_edit_access(
        self, client, make_collection, make_model, make_user, headers_for, grant_role
    ):
        folder = make_collection("Readable")
        model = make_model(collection=folder)
        reader = make_user()
        grant_role(reader, folder, CollectionRole.VIEW)
        page = client.get(SELECTION, headers=headers_for(reader)).json()
        assert [row["id"] for row in page["models"]] == [model.id]

        response = client.post(
            "/api/v1/models/batch/tags",
            json={
                "model_ids": [model.id],
                "expected_versions": _versions(page),
                "add": ["Mine"],
            },
            headers=headers_for(reader)
            | {"X-PrintStash-Edit-Contract": "conditional-v1"},
        )

        assert response.status_code == 403, response.text
