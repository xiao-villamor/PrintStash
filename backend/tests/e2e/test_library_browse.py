"""Mixed Library continuation keeps scrolling across a conditional edit.

The continuation reads after the last card shown, and its page reports the
advanced revision so the client refreshes the rows above its position.
"""

import pytest

from tests.factories import build_file, build_model, build_multipart_model


class TestLibraryBrowse:
    @pytest.mark.asyncio
    async def test_continues_library_across_conditional_edit(
        self, api, e2e_db, superuser_headers
    ):
        model = build_model(e2e_db, "A member")
        group = build_multipart_model(e2e_db, "B set")
        composed = await api.put(
            f"/api/v1/multipart-models/{group.id}/parts",
            headers=superuser_headers,
            json={"parts": [{"name": "Body", "model_ids": [model.id]}]},
        )
        assert composed.status_code == 200, composed.text
        first = await api.get(
            "/api/v1/models/browse",
            headers=superuser_headers,
            params={"limit": 1, "sort": "name-asc"},
        )
        assert first.status_code == 200, first.text
        assert first.json()["total"] == 2
        edited = await api.patch(
            f"/api/v1/models/{model.id}",
            headers={
                **superuser_headers,
                "X-PrintStash-Edit-Contract": "conditional-v1",
                "If-Match": f'"model-{model.id}-e{model.edit_epoch}-v1"',
            },
            json={"name": "Renamed"},
        )
        assert edited.status_code == 200, edited.text

        continued = await api.get(
            "/api/v1/models/browse",
            headers=superuser_headers,
            params={
                "limit": 1,
                "sort": "name-asc",
                "cursor": first.json()["next_cursor"],
            },
        )

        assert continued.status_code == 200, continued.text
        assert [
            (row["kind"], row[row["kind"]]["id"]) for row in continued.json()["items"]
        ] == [("multipart", group.id)]
        assert continued.json()["browse_revision"] != first.json()["browse_revision"]
        refreshed = await api.get("/api/v1/models/browse", headers=superuser_headers)
        assert refreshed.status_code == 200, refreshed.text
        assert {
            (row["kind"], row[row["kind"]]["id"]) for row in refreshed.json()["items"]
        } == {("model", model.id), ("multipart", group.id)}

    @pytest.mark.asyncio
    async def test_reads_a_finished_print_for_the_displayed_cards(
        self, api, e2e_db, superuser_headers
    ):
        model = build_model(e2e_db, "Displayed")
        file = build_file(e2e_db, model, filename="a.gcode", recommended=True)
        displayed = await api.get("/api/v1/models/browse", headers=superuser_headers)

        recorded = await api.post(
            f"/api/v1/models/{model.id}/print-jobs",
            headers=superuser_headers,
            json={
                "file_id": file.id,
                "printer_name": "Workshop",
                "state": "completed",
            },
        )
        assert recorded.is_success, recorded.text

        revision = await api.get(
            "/api/v1/models/browse/revision", headers=superuser_headers
        )
        assert revision.json()["browse_revision"] != displayed.json()["browse_revision"]
        cards = await api.get(
            "/api/v1/models/browse/card-revisions",
            headers=superuser_headers,
            params={"model_id": model.id},
        )
        assert cards.status_code == 200, cards.text
        [card] = cards.json()["items"]
        assert card["file_id"] == file.id
        assert card["outcomes"] == [
            {"state": "completed", "printer_name": "Workshop", "count": 1}
        ]

    @pytest.mark.asyncio
    async def test_reads_thumbnail_arrival_without_rebuilding_displayed_cards(
        self, api, e2e_db, superuser_headers
    ):
        model = build_model(e2e_db, "Displayed")
        page_response = await api.get(
            "/api/v1/models/browse", headers=superuser_headers
        )
        assert page_response.status_code == 200, page_response.text
        displayed = page_response.json()
        model.thumbnail_path = "123.png"
        e2e_db.add(model)
        e2e_db.commit()
        response = await api.get(
            "/api/v1/models/browse/thumbnails",
            headers=superuser_headers,
            params={"model_id": model.id},
        )
        assert response.status_code == 200, response.text
        assert response.json() == {
            "items": [
                {
                    "model_id": model.id,
                    "thumbnail_url": "/api/v1/files/123/thumbnail",
                    # No live mesh Artifact: only the cover can be shown.
                    "previews": {
                        "kind": "none",
                        "cover_camera": "unknown",
                        "source_images": [],
                        "cover_image_kind": "render",
                    },
                    # Never measured: no mesh File.
                    "bounding_box": None,
                }
            ],
            "authorization_revision": displayed["authorization_revision"],
        }
        assert displayed["items"][0]["model"]["thumbnail_url"] is None
        revision = await api.get(
            "/api/v1/models/browse/revision", headers=superuser_headers
        )
        # A thumbnail arrival is read through its own endpoint; it must not make
        # the displayed page look stale (browse contract v2).
        assert revision.json()["browse_revision"] == displayed["browse_revision"]

    @pytest.mark.asyncio
    async def test_preserves_mixed_order_across_continuation(
        self, api, e2e_db, superuser_headers
    ):
        first = build_model(e2e_db, "A")
        tied = build_multipart_model(e2e_db, "A")
        second = build_model(e2e_db, "B")
        last = build_multipart_model(e2e_db, "C")
        cursor = None
        observed = []
        for _ in range(4):
            params = {"limit": 1, "sort": "name-asc"}
            if cursor is not None:
                params["cursor"] = cursor
            response = await api.get(
                "/api/v1/models/browse", headers=superuser_headers, params=params
            )
            assert response.status_code == 200, response.text
            body = response.json()
            observed.extend(
                (row["kind"], row[row["kind"]]["id"]) for row in body["items"]
            )
            cursor = body["next_cursor"]
        assert observed == [
            ("model", first.id),
            ("multipart", tied.id),
            ("model", second.id),
            ("multipart", last.id),
        ]
        assert cursor is None
