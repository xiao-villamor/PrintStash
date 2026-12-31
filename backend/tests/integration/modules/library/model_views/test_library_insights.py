"""What Home says about the library: its heaviest Models, its growth and its collections.

Each read counts only live Models the caller can view. A trashed Model or file
never adds weight, and a member never learns the size or count of a
collection nobody shared with them.
"""

from __future__ import annotations

from datetime import datetime

from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.time import utcnow
from app.modules.library.model_views.library_insights import library_growth
from tests.factories.protocols import MakeUser
from tests.integration.conftest import HeadersFor

HEAVIEST = "/api/v1/models/stats/heaviest"
GROWTH = "/api/v1/models/stats/growth"
COLLECTIONS = "/api/v1/models/stats/collections"


class TestHeaviestModels:
    def test_requires_an_account(self, client: TestClient):
        assert client.get(HEAVIEST).status_code == 401

    def test_orders_models_by_the_size_of_their_live_files(
        self, client: TestClient, auth_headers, make_model, make_file
    ):
        small = make_model("Clip")
        make_file(small, size_bytes=300)
        large = make_model("Enclosure")
        make_file(large, size_bytes=900)
        make_file(large, size_bytes=100)
        make_file(small, size_bytes=5_000, trashed=True)

        body = client.get(HEAVIEST, headers=auth_headers).json()

        assert body == [
            {
                "model_id": large.id,
                "name": "Enclosure",
                "size_bytes": 1000,
                "file_count": 2,
            },
            {"model_id": small.id, "name": "Clip", "size_bytes": 300, "file_count": 1},
        ]

    def test_leaves_out_a_trashed_model(
        self, client: TestClient, auth_headers, make_model, make_file
    ):
        make_file(make_model("Old", trashed=True), size_bytes=9_000)

        assert client.get(HEAVIEST, headers=auth_headers).json() == []

    def test_stops_at_the_limit(
        self, client: TestClient, auth_headers, make_model, make_file
    ):
        for size in (100, 200, 300):
            make_file(make_model(f"Part {size}"), size_bytes=size)

        body = client.get(HEAVIEST, params={"limit": 2}, headers=auth_headers).json()

        assert [row["size_bytes"] for row in body] == [300, 200]

    def test_counts_only_models_a_member_can_view(
        self,
        client: TestClient,
        make_user: MakeUser,
        headers_for: HeadersFor,
        grant_role,
        make_collection,
        make_model,
        make_file,
    ):
        member = make_user()
        shared = make_collection("Shared")
        grant_role(member, shared)
        make_file(make_model("Visible", collection=shared), size_bytes=10)
        make_file(
            make_model("Private", collection=make_collection("Private")), size_bytes=99
        )

        body = client.get(HEAVIEST, headers=headers_for(member)).json()

        assert [row["name"] for row in body] == ["Visible"]


class TestLibraryGrowth:
    def test_requires_an_account(self, client: TestClient):
        assert client.get(GROWTH).status_code == 401

    def test_buckets_added_models_by_week_from_monday(
        self, db_session: Session, make_user: MakeUser, make_model, make_file
    ):
        admin = make_user(superuser=True)
        wednesday = datetime(2026, 12, 16, 9)
        make_file(make_model("This week", created_at=datetime(2026, 12, 14, 0, 5)))
        make_model("Last Sunday", created_at=datetime(2026, 12, 13, 23, 55))
        make_model("Last Monday", created_at=datetime(2026, 12, 7, 0, 0))
        make_model("Too old", created_at=datetime(2026, 11, 29, 12))

        growth = library_growth(db_session, admin, weeks=3, now=wednesday)

        assert [(week.starts_on.isoformat(), week.added) for week in growth.weeks] == [
            ("2026-11-30", 0),
            ("2026-12-07", 2),
            ("2026-12-14", 1),
        ]
        assert (growth.model_count, growth.file_count) == (4, 1)

    def test_counts_only_what_a_member_can_view(
        self,
        client: TestClient,
        make_user: MakeUser,
        headers_for: HeadersFor,
        grant_role,
        make_collection,
        make_model,
    ):
        member = make_user()
        shared = make_collection("Shared")
        grant_role(member, shared)
        make_model("Visible", collection=shared, created_at=utcnow())
        make_model(
            "Private", collection=make_collection("Private"), created_at=utcnow()
        )

        body = client.get(
            GROWTH, params={"weeks": 1}, headers=headers_for(member)
        ).json()

        assert body["model_count"] == 1
        assert body["collection_count"] == 1
        assert body["weeks"][-1]["added"] == 1

    def test_counts_the_same_entries_the_library_lists(
        self,
        client: TestClient,
        auth_headers,
        make_collection,
        make_model,
        make_multipart_model,
    ):
        parent = make_collection("Workshop")
        jigs = make_collection("Jigs", parent=parent)
        kits = make_collection("Kits", parent=parent)
        make_model("Clip", collection=jigs)
        make_model("Loose")
        make_multipart_model("Lamp", collection=kits)
        make_multipart_model("Old lamp", collection=parent, trashed=True)

        body = client.get(GROWTH, headers=auth_headers).json()
        listed = client.get("/api/v1/models/browse", headers=auth_headers).json()

        assert (body["model_count"], body["multipart_model_count"]) == (2, 1)
        assert listed["total"] == 3
        assert (body["collection_count"], body["collections_with_content"]) == (3, 2)

    def test_hides_sets_a_member_cannot_view(
        self,
        client: TestClient,
        make_user: MakeUser,
        headers_for: HeadersFor,
        grant_role,
        make_collection,
        make_multipart_model,
    ):
        member = make_user()
        shared = make_collection("Shared")
        grant_role(member, shared)
        make_multipart_model("Visible", collection=shared)
        make_multipart_model("Private", collection=make_collection("Private"))

        body = client.get(GROWTH, headers=headers_for(member)).json()

        assert body["multipart_model_count"] == 1
        assert body["collection_count"] == 1

    def test_refuses_more_than_a_year_of_weeks(self, client: TestClient, auth_headers):
        response = client.get(GROWTH, params={"weeks": 53}, headers=auth_headers)

        assert response.status_code == 422


class TestLargestCollections:
    def test_requires_an_account(self, client: TestClient):
        assert client.get(COLLECTIONS).status_code == 401

    def test_orders_collections_by_their_live_models(
        self, client: TestClient, auth_headers, make_collection, make_model
    ):
        boxes = make_collection("Boxes")
        tools = make_collection("Tools")
        for name in ("A", "B"):
            make_model(name, collection=tools)
        make_model("C", collection=boxes)
        for name in ("Gone 1", "Gone 2"):
            make_model(name, collection=boxes, trashed=True)

        body = client.get(COLLECTIONS, headers=auth_headers).json()

        assert [(row["name"], row["model_count"]) for row in body] == [
            ("Tools", 2),
            ("Boxes", 1),
        ]
        assert body[0]["path"] == tools.path

    def test_ranks_a_collection_by_everything_it_lists(
        self,
        client: TestClient,
        auth_headers,
        make_collection,
        make_model,
        make_multipart_model,
    ):
        clips = make_collection("Clips")
        make_model("Clip", collection=clips)
        kits = make_collection("Kits")
        for name in ("Lamp", "Robot"):
            make_multipart_model(name, collection=kits)

        body = client.get(COLLECTIONS, headers=auth_headers).json()

        assert [
            (row["name"], row["model_count"], row["multipart_model_count"])
            for row in body
        ] == [("Kits", 0, 2), ("Clips", 1, 0)]

    def test_breaks_ties_by_name(
        self, client: TestClient, auth_headers, make_collection, make_model
    ):
        for name in ("Zinc", "Alpha"):
            make_model(f"{name} part", collection=make_collection(name))

        body = client.get(COLLECTIONS, params={"limit": 1}, headers=auth_headers).json()

        assert [row["name"] for row in body] == ["Alpha"]

    def test_hides_a_collection_shared_with_nobody(
        self,
        client: TestClient,
        make_user: MakeUser,
        headers_for: HeadersFor,
        grant_role,
        make_collection,
        make_model,
    ):
        member = make_user()
        shared = make_collection("Shared")
        grant_role(member, shared)
        make_model("Visible", collection=shared)
        for name in ("P1", "P2"):
            make_model(name, collection=make_collection(f"Private {name}"))

        body = client.get(COLLECTIONS, headers=headers_for(member)).json()

        assert [row["name"] for row in body] == ["Shared"]
