"""Reading the library: the grid, the cursor page, the outliner, the facets, the trash.

Five endpoints share one filter object, and the one thing they must agree on is who is
allowed to ask what. Filtering by printer joins against printer state, which an ordinary
user has no business reading, so `printer_id` and `printer_presence` are **superuser-only
on all three** endpoints that accept them — a gate that is easy to add to one and forget on
the next two.

The cursor page is the grid's real pagination. Its cursor encodes the sort and filters it
was issued under, so presenting it back under a different sort is a 400 rather than a page
resumed from a meaningless position. And the outliner is deliberately thin: it feeds a
tree of thousands of leaves, so it returns only identity, location and the captured
editing base needed for a conditional drag.
"""

from __future__ import annotations

import base64
import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    FileRevisionStatus,
    FileType,
    Model,
    PrintJobState,
)
from tests.factories import (
    bearer,
    build_design_version,
    build_file,
    build_model,
    grant_collection_role,
)

OUTLINER_FIELDS = {
    "id",
    "name",
    "edit_epoch",
    "edit_version",
    "collection",
    "collection_id",
    "collection_label",
}
PRINTER_FILTERS = [
    pytest.param({"printer_id": 1}, id="printer_id"),
    pytest.param({"printer_presence": "any"}, id="printer_presence"),
]


class TestRemovedGroupingRoute:
    def test_is_unavailable(self, client: TestClient, auth_headers) -> None:
        response = client.get("/api/v1/families", headers=auth_headers)

        assert response.status_code == 404


@pytest.fixture
def make_model(db_session: Session):
    made = {"n": 0}

    def build(name: str, **overrides) -> Model:
        made["n"] += 1
        return build_model(
            db_session,
            name=name,
            slug=f"listing-{made['n']}",
            hash=f"{made['n']:064d}",
            **overrides,
        )

    return build


class TestListModels:
    @pytest.mark.parametrize("query", ["family_id=1", "browse=families_collapsed"])
    def test_rejects_retired_group_queries(
        self, client: TestClient, auth_headers, query: str
    ) -> None:
        response = client.get(f"/api/v1/models?{query}", headers=auth_headers)

        assert response.status_code == 422, response.text
        assert response.json()["detail"] == "model_filters_invalid"

    def test_lists_the_library(
        self, client: TestClient, auth_headers, make_model
    ) -> None:
        row = make_model("Bracket")

        response = client.get("/api/v1/models", headers=auth_headers)

        assert response.status_code == 200, response.text
        assert row.id in {item["id"] for item in response.json()}

    def test_hides_a_trashed_model(
        self, client: TestClient, auth_headers, make_model
    ) -> None:
        row = make_model("Trashed bracket", deleted_at=utcnow())

        response = client.get("/api/v1/models", headers=auth_headers)

        assert row.id not in {item["id"] for item in response.json()}

    def test_matches_a_name_substring(
        self, client: TestClient, auth_headers, make_model
    ) -> None:
        wanted = make_model("Articulated Dragon")
        make_model("Bracket")

        response = client.get("/api/v1/models?q=dragon", headers=auth_headers)

        assert [item["id"] for item in response.json()] == [wanted.id]

    @pytest.mark.parametrize("query", PRINTER_FILTERS)
    def test_refuses_a_printer_filter_from_an_ordinary_user(
        self, client: TestClient, user_headers, query: dict
    ) -> None:
        response = client.get(
            "/api/v1/models", headers=user_headers("list-ordinary"), params=query
        )

        # The filter joins against printer state, which is not theirs to read.
        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "admin_required"

    def test_rejects_an_unauthenticated_caller(self, client: TestClient) -> None:
        assert client.get("/api/v1/models").status_code == 401


class TestPageModels:
    @pytest.mark.parametrize(
        ("material", "order"), [("PLA", "name-asc"), ("PETG", "name-desc")]
    )
    def test_structured_filter_cursor_cost_stays_bounded(
        self,
        client,
        db_session,
        make_collection,
        make_model,
        make_print_job,
        make_user,
        sql_statements,
        material,
        order,
    ):
        viewer = make_user()
        shared = make_collection("Shared")
        lab = make_collection("Lab", parent=shared)
        hidden = make_collection("Hidden")
        grant_collection_role(db_session, viewer, shared)
        headers = bearer(viewer)
        expected = []
        bounds = []
        for i in range(120):
            visible = i % 7 != 6
            label = f"Rig {i:03d}"
            model = make_model(label, collection=lab if visible else hidden)
            resin = "PETG" if i % 3 == 0 else "PLA"
            file = build_file(
                db_session,
                model,
                file_type=FileType.GCODE,
                metadata={"material_type": resin},
            )
            state = PrintJobState.FAILED if i % 5 == 4 else PrintJobState.COMPLETED
            make_print_job(file, state=state)
            if visible and resin == material and state == PrintJobState.COMPLETED:
                expected.append(label)
            if i not in (29, 119):
                continue
            params = {
                "collection": shared.path,
                "q": "Rig",
                "file_type": "gcode",
                "material_type": material,
                "print_outcome": "completed",
                "sort": order,
                "limit": 2,
            }
            labels = sorted(expected, reverse=order == "name-desc")
            at_size = []
            for page in range(2):
                with sql_statements.recording():
                    response = client.get(
                        "/api/v1/models/page", headers=headers, params=params
                    )
                assert response.status_code == 200, response.text
                result = response.json()
                assert result["total"] == len(labels)
                assert [r["name"] for r in result["items"]] == labels[
                    2 * page : 2 * page + 2
                ]
                params["cursor"] = result["next_cursor"]
                at_size.append(
                    (sql_statements.count, sql_statements.max_bound_parameters)
                )
            bounds.append(at_size)
        assert bounds[0] == bounds[1], bounds

    def test_returns_a_page_in_the_requested_order(
        self, client: TestClient, auth_headers, make_model
    ) -> None:
        make_model("API Page Zulu")
        make_model("API Page Alpha")

        response = client.get(
            "/api/v1/models/page",
            headers=auth_headers,
            params={"q": "API Page", "sort": "name-asc", "limit": 1},
        )

        assert response.status_code == 200, response.text
        assert [item["name"] for item in response.json()["items"]] == ["API Page Alpha"]

    def test_a_card_shows_only_the_active_design_version(
        self, client: TestClient, db_session: Session, auth_headers, make_model
    ) -> None:
        model = make_model("API Page Versioned")
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        for version, size, label, minutes in (
            (v1, 20.0, "v1 plate", 30),
            (v2, 80.0, "v2 plate", 90),
        ):
            build_file(
                db_session,
                model,
                design_version=version,
                file_type=FileType.STL,
                metadata={"bbox_x_mm": size, "bbox_y_mm": size, "bbox_z_mm": size},
            )
            build_file(
                db_session,
                model,
                design_version=version,
                file_type=FileType.GCODE,
                recommended=True,
                revision_label=label,
                metadata={"estimated_time_s": minutes * 60},
            )

        response = client.get(
            "/api/v1/models/page",
            headers=auth_headers,
            params={"q": "API Page Versioned"},
        )

        [card] = response.json()["items"]
        assert card["file_count"] == 2
        assert card["gcode_file_count"] == 1
        assert card["bounding_box"] == {"x_mm": 20.0, "y_mm": 20.0, "z_mm": 20.0}
        assert card["recommended_revision_label"] == "v1 plate"
        assert card["print_summary"]["estimated_time_s"] == 30 * 60

    def test_readiness_follows_the_active_design_version(
        self, client: TestClient, db_session: Session, auth_headers, make_model
    ) -> None:
        model = make_model("API Page Readiness")
        v1 = build_design_version(db_session, model)
        build_file(
            db_session,
            model,
            design_version=v1,
            file_type=FileType.GCODE,
            recommended=True,
            status=FileRevisionStatus.KNOWN_GOOD,
        )
        build_design_version(db_session, model, parents=(v1,), activate=True)

        page = client.get(
            "/api/v1/models/page",
            headers=auth_headers,
            params={"q": "API Page Readiness", "revision_status": "known_good"},
        )
        facets = client.get(
            "/api/v1/models/facets",
            headers=auth_headers,
            params={"q": "API Page Readiness"},
        )

        assert page.json()["items"] == []
        assert facets.json()["revision_status"] == []

    def test_reports_the_total_behind_the_page(
        self, client: TestClient, auth_headers, make_model
    ) -> None:
        make_model("API Page Zulu")
        make_model("API Page Alpha")

        response = client.get(
            "/api/v1/models/page",
            headers=auth_headers,
            params={"q": "API Page", "sort": "name-asc", "limit": 1},
        )

        assert response.json()["total"] == 2

    def test_resumes_from_the_cursor_it_handed_back(
        self, client: TestClient, auth_headers, make_model
    ) -> None:
        make_model("API Page Zulu")
        make_model("API Page Alpha")
        params = {"q": "API Page", "sort": "name-asc", "limit": 1}
        cursor = client.get(
            "/api/v1/models/page", headers=auth_headers, params=params
        ).json()["next_cursor"]

        response = client.get(
            "/api/v1/models/page",
            headers=auth_headers,
            params={**params, "cursor": cursor},
        )

        assert [item["name"] for item in response.json()["items"]] == ["API Page Zulu"]

    def test_stops_handing_back_a_cursor_at_the_last_page(
        self, client: TestClient, auth_headers, make_model
    ) -> None:
        make_model("API Page Zulu")
        make_model("API Page Alpha")
        params = {"q": "API Page", "sort": "name-asc", "limit": 1}
        cursor = client.get(
            "/api/v1/models/page", headers=auth_headers, params=params
        ).json()["next_cursor"]

        response = client.get(
            "/api/v1/models/page",
            headers=auth_headers,
            params={**params, "cursor": cursor},
        )

        assert response.json()["next_cursor"] is None

    def test_refuses_a_cursor_it_did_not_issue(
        self, client: TestClient, auth_headers
    ) -> None:
        response = client.get(
            "/api/v1/models/page?cursor=not-a-cursor", headers=auth_headers
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "invalid_model_cursor"

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({"id": float("inf")}, id="infinite-id"),
            pytest.param({"total": float("inf")}, id="infinite-total"),
            pytest.param({"value": ["API Page Alpha"]}, id="list-as-the-name"),
            pytest.param(None, id="not-an-object"),
        ],
    )
    def test_refuses_an_edited_cursor(
        self, client: TestClient, auth_headers, make_model, change
    ) -> None:
        make_model("API Page Zulu")
        make_model("API Page Alpha")
        params = {"q": "API Page", "sort": "name-asc", "limit": 1}
        cursor = client.get(
            "/api/v1/models/page", headers=auth_headers, params=params
        ).json()["next_cursor"]
        payload = json.loads(base64.urlsafe_b64decode(cursor + "=="))
        edited = [payload] if change is None else payload | change

        response = client.get(
            "/api/v1/models/page",
            headers=auth_headers,
            params={
                **params,
                "cursor": base64.urlsafe_b64encode(
                    json.dumps(edited).encode()
                ).decode(),
            },
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "invalid_model_cursor"

    def test_refuses_a_cursor_presented_under_a_different_sort(
        self, client: TestClient, auth_headers, make_model
    ) -> None:
        make_model("API Sort Zulu")
        make_model("API Sort Alpha")
        cursor = client.get(
            "/api/v1/models/page",
            headers=auth_headers,
            params={"q": "API Sort", "sort": "name-asc", "limit": 1},
        ).json()["next_cursor"]

        response = client.get(
            "/api/v1/models/page",
            headers=auth_headers,
            params={"q": "API Sort", "sort": "date-desc", "limit": 1, "cursor": cursor},
        )

        # Resuming under another sort would restart from a meaningless position.
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "invalid_model_cursor"

    def test_labels_an_item_with_its_collections_names(
        self, client: TestClient, auth_headers, make_collection, make_model
    ) -> None:
        parts = make_collection("Parts")
        make_model(
            "Labelled", collection=make_collection("Wall Brackets", parent=parts)
        )

        response = client.get("/api/v1/models/page", headers=auth_headers)

        assert response.json()["items"][0]["collection_label"] == "Parts/Wall Brackets"

    def test_leaves_an_item_outside_any_collection_unlabelled(
        self, client: TestClient, auth_headers, make_model
    ) -> None:
        make_model("Loose")

        response = client.get("/api/v1/models/page", headers=auth_headers)

        assert response.json()["items"][0]["collection_label"] is None

    def test_labels_a_viewers_item_without_ancestors_above_the_grant(
        self,
        client: TestClient,
        make_collection,
        make_model,
        make_user,
        grant_role,
        headers_for,
    ) -> None:
        brackets = make_collection("Brackets", parent=make_collection("Parts"))
        make_model("Shared", collection=brackets)
        viewer = make_user("label-reader")
        grant_role(viewer, brackets, CollectionRole.VIEW)

        response = client.get("/api/v1/models/page", headers=headers_for(viewer))

        assert response.json()["items"][0]["collection_label"] == "Brackets"

    def test_rejects_a_limit_past_the_cap(
        self, client: TestClient, auth_headers
    ) -> None:
        response = client.get("/api/v1/models/page?limit=201", headers=auth_headers)

        assert response.status_code == 422, response.text

    @pytest.mark.parametrize("query", PRINTER_FILTERS)
    def test_refuses_a_printer_filter_from_an_ordinary_user(
        self, client: TestClient, user_headers, query: dict
    ) -> None:
        response = client.get(
            "/api/v1/models/page", headers=user_headers("page-ordinary"), params=query
        )

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "admin_required"

    def test_surfaces_an_error_it_has_no_mapping_for(
        self, client: TestClient, auth_headers, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.api.v1 import models as models_api

        def unexpected(*_args: object, **_kwargs: object):
            raise ValueError("something_nobody_planned_for")

        monkeypatch.setattr(models_api.models_pagination, "page_items", unexpected)

        # Only the cursor error becomes a 400; anything else is a bug, and
        # reporting a bug as a client error is how it stays unfixed.
        with pytest.raises(ValueError, match="something_nobody_planned_for"):
            client.get("/api/v1/models/page", headers=auth_headers)

    def test_rejects_an_unauthenticated_caller(self, client: TestClient) -> None:
        assert client.get("/api/v1/models/page").status_code == 401


class TestOutlinerModels:
    def test_lists_every_leaf(
        self, client: TestClient, auth_headers, make_model
    ) -> None:
        row = make_model("Outliner Leaf")

        response = client.get("/api/v1/models/outliner", headers=auth_headers)

        assert response.status_code == 200, response.text
        assert row.id in {item["id"] for item in response.json()}

    def test_returns_only_the_fields_the_tree_needs(
        self, client: TestClient, auth_headers, make_model
    ) -> None:
        row = make_model("Outliner Leaf")

        response = client.get("/api/v1/models/outliner", headers=auth_headers)

        # This feeds a tree of thousands of leaves; anything more is bytes wasted.
        leaf = next(item for item in response.json() if item["id"] == row.id)
        assert set(leaf) == OUTLINER_FIELDS

    def test_labels_a_leaf_with_its_collections_names(
        self, client: TestClient, auth_headers, make_collection, make_model
    ) -> None:
        parts = make_collection("Parts")
        make_model("Leaf", collection=make_collection("Wall Brackets", parent=parts))

        response = client.get("/api/v1/models/outliner", headers=auth_headers)

        assert response.json()[0]["collection_label"] == "Parts/Wall Brackets"

    @pytest.mark.parametrize("query", PRINTER_FILTERS)
    def test_refuses_a_printer_filter_from_an_ordinary_user(
        self, client: TestClient, user_headers, query: dict
    ) -> None:
        response = client.get(
            "/api/v1/models/outliner",
            headers=user_headers("outliner-ordinary"),
            params=query,
        )

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "admin_required"

    def test_rejects_an_unauthenticated_caller(self, client: TestClient) -> None:
        assert client.get("/api/v1/models/outliner").status_code == 401


class TestModelFacets:
    def test_counts_the_facets_of_the_current_filter(
        self, client: TestClient, auth_headers, make_model
    ) -> None:
        make_model("Faceted bracket")

        response = client.get("/api/v1/models/facets", headers=auth_headers)

        assert response.status_code == 200, response.text
        assert "file_type" in response.json()

    @pytest.mark.parametrize("query", PRINTER_FILTERS)
    def test_refuses_a_printer_filter_from_an_ordinary_user(
        self, client: TestClient, user_headers, query: dict
    ) -> None:
        response = client.get(
            "/api/v1/models/facets",
            headers=user_headers("facets-ordinary"),
            params=query,
        )

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "admin_required"

    def test_rejects_an_unauthenticated_caller(self, client: TestClient) -> None:
        assert client.get("/api/v1/models/facets").status_code == 401


class TestListTrash:
    def test_lists_a_trashed_model(
        self, client: TestClient, auth_headers, make_model
    ) -> None:
        row = make_model("Trashed bracket", deleted_at=utcnow())

        response = client.get("/api/v1/models/trash", headers=auth_headers)

        assert response.status_code == 200, response.text
        assert row.id in {item["id"] for item in response.json()}

    def test_leaves_out_a_model_that_is_still_live(
        self, client: TestClient, auth_headers, make_model
    ) -> None:
        row = make_model("Live bracket")

        response = client.get("/api/v1/models/trash", headers=auth_headers)

        assert row.id not in {item["id"] for item in response.json()}

    def test_says_when_each_trashed_model_will_be_purged(
        self, client: TestClient, auth_headers, make_model
    ) -> None:
        row = make_model("Expiring bracket", deleted_at=utcnow())

        response = client.get("/api/v1/models/trash", headers=auth_headers)

        listed = next(item for item in response.json() if item["id"] == row.id)
        assert listed["expires_at"] is not None

    def test_rejects_a_limit_past_the_cap(
        self, client: TestClient, auth_headers
    ) -> None:
        response = client.get("/api/v1/models/trash?limit=501", headers=auth_headers)

        assert response.status_code == 422, response.text

    def test_rejects_an_unauthenticated_caller(self, client: TestClient) -> None:
        assert client.get("/api/v1/models/trash").status_code == 401
