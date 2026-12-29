"""Collection share links: a public, unauthenticated window on part of the library.

Everything under ``/shared-collections/{token}`` answers without credentials, so
each handler must prove that what it returns is inside the link. The ways this
surface could leak, each with a row below:

* **Dead links.** Unknown, expired, revoked, a Model link used here, a creator who
  is deactivated or lost access: one identical 404.
* **Outside the link.** Siblings, unticked subcollections, trashed or moved Models,
  and references sealed for another link are not reachable by any route.
* **Too much about what is inside.** No ids, paths, notes, costs, printers or
  slicer settings, and sliced files are not offered at all.
* **More than was allowed.** Downloads and requests are separate switches.

The management half needs EDIT on every Collection the link would open.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db.models import Collection, CollectionRole, File, Model, ShareLink, User
from app.db.stored_ids import stored_id
from app.modules.sharing.references import LinkReferences, ReferenceKind
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import build_design_version, build_stored_file

TOKEN = "collection-link-token"
ROOT = f"/api/v1/shared-collections/{TOKEN}"
IMAGE = f"{'a' * 64}.png"

COLLECTION_FIELDS = {
    "name",
    "readme",
    "cover",
    "allow_download",
    "allow_requests",
    "request_retention_days",
}
MODEL_FIELDS = {"ref", "name", "has_thumbnail", "description", "files", "preview_look"}
FILE_FIELDS = {
    "ref",
    "original_filename",
    "file_type",
    "size_bytes",
    "bbox_x_mm",
    "bbox_y_mm",
    "bbox_z_mm",
    "triangle_count",
    "viewer_mesh_version",
}
FILE_ROUTES = ("stl", "viewer-mesh", "download")


def _model_ref(link: ShareLink, model: Model) -> str:
    return LinkReferences(stored_id(link)).seal(ReferenceKind.MODEL, stored_id(model))


def _file_ref(link: ShareLink, file: File) -> str:
    return LinkReferences(stored_id(link)).seal(ReferenceKind.FILE, stored_id(file))


def _names(client: TestClient, query: str = "") -> list[str]:
    response = client.get(f"{ROOT}/models{query}")
    assert response.status_code == 200, response.text
    return [item["name"] for item in response.json()["items"]]


@pytest.fixture
def owner(make_user) -> User:
    return make_user("owner", superuser=True)


@pytest.fixture
def shelf(make_collection) -> Collection:
    return make_collection("Workshop")


@pytest.fixture
def member(make_user, grant_role, shelf: Collection) -> User:
    user = make_user("member")
    grant_role(user, shelf, CollectionRole.EDIT)
    return user


@pytest.fixture
def link(make_collection_share_link, shelf: Collection, owner: User) -> ShareLink:
    return make_collection_share_link(
        shelf, owner, token=TOKEN, include_descendants=True, allow_download=True
    )


@pytest.fixture
def stored_model(db_session: Session, make_model, shelf: Collection) -> Model:
    model = make_model("Cube", collection=shelf)
    build_stored_file(db_session, get_backend(), model, filename="cube.stl")
    return model


class TestSharedCollection:
    def test_opens_without_credentials(
        self, client: TestClient, link: ShareLink, db_session: Session
    ) -> None:
        response = client.get(ROOT)

        assert response.status_code == 200, response.text
        assert response.json()["name"] == "Workshop"
        db_session.refresh(link)
        assert link.access_count == 1

    def test_describes_only_the_public_fields(
        self, client: TestClient, link: ShareLink
    ) -> None:
        assert set(client.get(ROOT).json()) == COLLECTION_FIELDS

    def test_shows_a_cover_chosen_from_models_inside(
        self,
        client: TestClient,
        db_session: Session,
        link: ShareLink,
        shelf: Collection,
        make_model,
    ) -> None:
        inside = make_model("Inside", collection=shelf)
        outside = make_model("Outside")
        shelf.cover_selection = {
            "kind": "models",
            "model_ids": [outside.id, inside.id],
        }
        db_session.add(shelf)
        db_session.commit()

        cover = client.get(ROOT).json()["cover"]

        assert cover == {"kind": "models", "model_refs": [_model_ref(link, inside)]}

    def test_serves_readme_images_through_the_link(
        self,
        client: TestClient,
        db_session: Session,
        link: ShareLink,
        shelf: Collection,
    ) -> None:
        shelf.readme = f"![Shelf](/api/v1/collections/{shelf.id}/images/{IMAGE})"
        db_session.add(shelf)
        db_session.commit()
        backend = get_backend()
        backend.write_bytes(
            b"picture", backend.collection_image_key(stored_id(shelf), IMAGE)
        )

        readme = client.get(ROOT).json()["readme"]
        image = client.get(f"{ROOT}/images/{IMAGE}")

        assert readme == f"![Shelf]({ROOT}/images/{IMAGE})"
        assert image.content == b"picture"
        assert image.headers["cache-control"] == "private, no-store"

    def test_hides_a_stored_image_the_page_does_not_show(
        self, client: TestClient, link: ShareLink, shelf: Collection
    ) -> None:
        backend = get_backend()
        backend.write_bytes(
            b"old", backend.collection_image_key(stored_id(shelf), IMAGE)
        )

        assert client.get(f"{ROOT}/images/{IMAGE}").status_code == 404


class TestDeadLinks:
    @pytest.mark.parametrize(
        "path", ["", "/models", "/models/x", "/models/x/thumbnail", "/files/x/stl"]
    )
    def test_answers_an_unknown_token_with_not_found(
        self, client: TestClient, path: str
    ) -> None:
        response = client.get(f"/api/v1/shared-collections/unknown{path}")

        assert (response.status_code, response.json()) == (
            404,
            {"detail": "not_found"},
        )

    @pytest.mark.parametrize("ended", [{"expired": True}, {"revoked": True}])
    def test_answers_an_ended_link_with_not_found(
        self,
        client: TestClient,
        make_collection_share_link,
        shelf: Collection,
        owner: User,
        ended: dict[str, bool],
    ) -> None:
        make_collection_share_link(shelf, owner, token=TOKEN, **ended)

        response = client.get(ROOT)

        assert (response.status_code, response.json()) == (
            404,
            {"detail": "not_found"},
        )

    def test_refuses_a_model_link(
        self, client: TestClient, make_share_link, make_model
    ) -> None:
        make_share_link(make_model(), token=TOKEN)

        assert client.get(ROOT).status_code == 404

    def test_is_refused_by_the_model_link_routes(
        self, client: TestClient, link: ShareLink
    ) -> None:
        assert client.get(f"/api/v1/share/{TOKEN}").status_code == 404

    @pytest.mark.parametrize("change", [{"is_active": False}, {"deleted": True}])
    def test_dies_with_its_creators_account(
        self,
        client: TestClient,
        db_session: Session,
        link: ShareLink,
        owner: User,
        change: dict[str, bool],
    ) -> None:
        owner.is_active = change.get("is_active", True)
        owner.deleted_at = owner.created_at if "deleted" in change else None
        db_session.add(owner)
        db_session.commit()

        assert client.get(ROOT).status_code == 404

    def test_dies_when_its_creator_loses_the_collection(
        self,
        client: TestClient,
        db_session: Session,
        make_collection_share_link,
        make_user,
        grant_role,
        shelf: Collection,
    ) -> None:
        creator = make_user("creator")
        grant = grant_role(creator, shelf, CollectionRole.EDIT)
        make_collection_share_link(shelf, creator, token=TOKEN)
        assert client.get(ROOT).status_code == 200

        db_session.delete(grant)
        db_session.commit()

        assert client.get(ROOT).status_code == 404

    def test_dies_with_a_trashed_collection(
        self, client: TestClient, db_session: Session, link: ShareLink, shelf
    ) -> None:
        shelf.deleted_at = shelf.created_at
        db_session.add(shelf)
        db_session.commit()

        assert client.get(ROOT).status_code == 404


class TestSharedModels:
    def test_lists_models_by_name(
        self, client: TestClient, link: ShareLink, shelf: Collection, make_model
    ) -> None:
        make_model("zebra", collection=shelf)
        make_model("Anchor", collection=shelf)

        assert _names(client) == ["Anchor", "zebra"]

    def test_is_empty_for_an_empty_collection(
        self, client: TestClient, link: ShareLink
    ) -> None:
        assert client.get(f"{ROOT}/models").json() == {
            "items": [],
            "next_cursor": None,
        }

    def test_pages_through_equal_names_without_gaps(
        self, client: TestClient, link: ShareLink, shelf: Collection, make_model
    ) -> None:
        first, second, third = (
            _model_ref(link, make_model(name, collection=shelf))
            for name in ("Clip", "clip", "Hook")
        )

        page = client.get(f"{ROOT}/models?limit=1").json()
        following = client.get(
            f"{ROOT}/models", params={"limit": 5, "cursor": page["next_cursor"]}
        ).json()

        assert [item["ref"] for item in page["items"] + following["items"]] == [
            first,
            second,
            third,
        ]
        assert following["next_cursor"] is None

    def test_searches_inside_the_link_only(
        self, client: TestClient, link: ShareLink, shelf: Collection, make_model
    ) -> None:
        make_model("Garden hook", collection=shelf)
        make_model("Clip", collection=shelf)
        make_model("Hidden hook")

        assert _names(client, "?q=HOOK") == ["Garden hook"]

    def test_treats_search_wildcards_as_text(
        self, client: TestClient, link: ShareLink, shelf: Collection, make_model
    ) -> None:
        make_model("Clip", collection=shelf)

        assert _names(client, "?q=%25") == []

    def test_includes_subcollections_when_the_link_says_so(
        self,
        client: TestClient,
        link: ShareLink,
        shelf: Collection,
        make_collection,
        make_model,
    ) -> None:
        make_model("Deep", collection=make_collection("Below", parent=shelf))

        assert _names(client) == ["Deep"]

    def test_leaves_out_subcollections_otherwise(
        self,
        client: TestClient,
        make_collection_share_link,
        shelf: Collection,
        owner: User,
        make_collection,
        make_model,
    ) -> None:
        make_collection_share_link(shelf, owner, token=TOKEN)
        make_model("Deep", collection=make_collection("Below", parent=shelf))

        assert _names(client) == []

    def test_hides_a_subcollection_its_creator_can_no_longer_see(
        self,
        client: TestClient,
        make_collection_share_link,
        make_user,
        grant_role,
        shelf: Collection,
        make_collection,
        make_model,
    ) -> None:
        creator = make_user("creator")
        grant_role(creator, shelf, CollectionRole.EDIT, include_descendants=False)
        make_collection_share_link(
            shelf, creator, token=TOKEN, include_descendants=True
        )
        make_model("Visible", collection=shelf)
        make_model("Withdrawn", collection=make_collection("Below", parent=shelf))

        assert _names(client) == ["Visible"]

    def test_hides_models_below_a_trashed_subcollection(
        self,
        client: TestClient,
        link: ShareLink,
        shelf: Collection,
        make_collection,
        make_model,
    ) -> None:
        gone = make_collection("Gone", parent=shelf, trashed=True)
        make_model("Orphan", collection=make_collection("Below", parent=gone))

        assert _names(client) == []

    @pytest.mark.parametrize("cursor", ["not-a-cursor", "AAAA", "%2F%2F", "x" * 4096])
    def test_refuses_a_forged_cursor(
        self, client: TestClient, link: ShareLink, cursor: str
    ) -> None:
        assert client.get(f"{ROOT}/models?cursor={cursor}").status_code == 404

    def test_bounds_the_page_size(self, client: TestClient, link: ShareLink) -> None:
        assert client.get(f"{ROOT}/models?limit=61").status_code == 422


class TestSharedModel:
    def test_shows_design_files_without_private_facts(
        self,
        client: TestClient,
        link: ShareLink,
        shelf: Collection,
        make_model,
        make_file,
    ) -> None:
        model = make_model(
            "Lamp",
            collection=shelf,
            slug="private-slug",
            description="A desk lamp",
            source_url="https://example.invalid/private-source",
        )
        make_file(
            model,
            filename="lamp.stl",
            path="private-dir/lamp.stl",
            revision_notes="private note",
            metadata={"bbox_x_mm": 12.5, "filament_cost": 4.2},
        )

        response = client.get(f"{ROOT}/models/{_model_ref(link, model)}")

        body = response.json()
        (file,) = body["files"]
        assert set(body) == MODEL_FIELDS
        assert set(file) == FILE_FIELDS
        assert (body["description"], file["bbox_x_mm"]) == ("A desk lamp", 12.5)
        assert "private" not in response.text
        assert "4.2" not in response.text

    @pytest.mark.parametrize("filename", ["cube.gcode", "cube.ctb", "cube.gcode.3mf"])
    def test_offers_no_sliced_file(
        self,
        client: TestClient,
        link: ShareLink,
        shelf: Collection,
        make_model,
        make_file,
        filename: str,
    ) -> None:
        model = make_model(collection=shelf)
        file = make_file(model, filename=filename)

        listed = client.get(f"{ROOT}/models/{_model_ref(link, model)}")
        served = client.get(f"{ROOT}/files/{_file_ref(link, file)}/download")

        assert listed.json()["files"] == []
        assert served.status_code == 404

    def test_shows_the_active_design_version_only(
        self,
        client: TestClient,
        db_session: Session,
        link: ShareLink,
        shelf: Collection,
        make_model,
        make_file,
    ) -> None:
        model = make_model(collection=shelf)
        old = make_file(model, filename="old.stl")
        build_design_version(db_session, model, activate=True)
        make_file(model, filename="new.stl")

        listed = client.get(f"{ROOT}/models/{_model_ref(link, model)}").json()

        assert [file["original_filename"] for file in listed["files"]] == ["new.stl"]
        assert client.get(f"{ROOT}/files/{_file_ref(link, old)}/stl").status_code == 404

    @pytest.mark.parametrize("path", ["", "/thumbnail"])
    def test_refuses_a_model_outside_the_link(
        self, client: TestClient, link: ShareLink, make_model, make_collection, path
    ) -> None:
        sibling = make_model("Sibling", collection=make_collection("Elsewhere"))

        response = client.get(f"{ROOT}/models/{_model_ref(link, sibling)}{path}")

        assert (response.status_code, response.json()) == (
            404,
            {"detail": "not_found"},
        )

    def test_refuses_a_plain_id(
        self, client: TestClient, link: ShareLink, stored_model: Model
    ) -> None:
        assert client.get(f"{ROOT}/models/{stored_model.id}").status_code == 404

    def test_refuses_a_reference_from_another_link(
        self,
        client: TestClient,
        link: ShareLink,
        make_collection_share_link,
        shelf: Collection,
        owner: User,
        stored_model: Model,
    ) -> None:
        other = make_collection_share_link(shelf, owner, token="another")

        response = client.get(f"{ROOT}/models/{_model_ref(other, stored_model)}")

        assert response.status_code == 404

    def test_forgets_a_trashed_model(
        self,
        client: TestClient,
        db_session: Session,
        link: ShareLink,
        stored_model: Model,
    ) -> None:
        stored_model.deleted_at = stored_model.created_at
        db_session.add(stored_model)
        db_session.commit()

        response = client.get(f"{ROOT}/models/{_model_ref(link, stored_model)}")

        assert response.status_code == 404

    def test_forgets_a_model_moved_out(
        self,
        client: TestClient,
        db_session: Session,
        link: ShareLink,
        stored_model: Model,
        make_collection,
    ) -> None:
        stored_model.collection_id = make_collection("Elsewhere").id
        db_session.add(stored_model)
        db_session.commit()

        response = client.get(f"{ROOT}/models/{_model_ref(link, stored_model)}")

        assert response.status_code == 404


class TestSharedThumbnail:
    def test_names_the_image_without_an_id(
        self,
        client: TestClient,
        db_session: Session,
        link: ShareLink,
        stored_model: Model,
    ) -> None:
        file = db_session.exec(
            select(File).where(File.model_id == stored_model.id)
        ).one()
        backend = get_backend()
        key = backend.thumbnail_key(stored_id(file))
        backend.write_bytes(b"picture", key)
        stored_model.thumbnail_file_id = file.id
        stored_model.thumbnail_path = key
        db_session.add(stored_model)
        db_session.commit()

        response = client.get(
            f"{ROOT}/models/{_model_ref(link, stored_model)}/thumbnail"
        )

        assert response.content == b"picture"
        assert "thumbnail.webp" in response.headers["content-disposition"]
        assert client.get(f"{ROOT}/models").json()["items"][0]["has_thumbnail"] is True

    def test_is_not_found_without_an_image(
        self, client: TestClient, link: ShareLink, stored_model: Model
    ) -> None:
        response = client.get(
            f"{ROOT}/models/{_model_ref(link, stored_model)}/thumbnail"
        )

        assert response.status_code == 404


class TestSharedFiles:
    def test_serves_the_mesh_of_a_model_inside(
        self,
        client: TestClient,
        db_session: Session,
        link: ShareLink,
        shelf: Collection,
        make_model,
    ) -> None:
        file = build_stored_file(
            db_session,
            get_backend(),
            make_model(collection=shelf),
            filename="cube.stl",
            data=b"solid",
        )

        response = client.get(f"{ROOT}/files/{_file_ref(link, file)}/stl")

        assert response.content == b"solid"
        assert response.headers["cache-control"] == "private, no-store"

    @pytest.mark.parametrize("route", FILE_ROUTES)
    def test_refuses_a_file_outside_the_link(
        self, client: TestClient, link: ShareLink, make_model, make_file, route: str
    ) -> None:
        file = make_file(make_model("Secret"), filename="secret.stl")

        response = client.get(f"{ROOT}/files/{_file_ref(link, file)}/{route}")

        assert (response.status_code, response.json()) == (
            404,
            {"detail": "not_found"},
        )

    @pytest.mark.parametrize("route", FILE_ROUTES)
    def test_refuses_a_trashed_file(
        self,
        client: TestClient,
        link: ShareLink,
        shelf: Collection,
        make_model,
        make_file,
        route: str,
    ) -> None:
        file = make_file(make_model(collection=shelf), filename="old.stl", trashed=True)

        response = client.get(f"{ROOT}/files/{_file_ref(link, file)}/{route}")

        assert response.status_code == 404

    def test_refuses_a_model_reference_as_a_file(
        self, client: TestClient, link: ShareLink, stored_model: Model
    ) -> None:
        response = client.get(f"{ROOT}/files/{_model_ref(link, stored_model)}/stl")

        assert response.status_code == 404

    def test_downloads_the_original_when_allowed(
        self,
        client: TestClient,
        db_session: Session,
        link: ShareLink,
        shelf: Collection,
        make_model,
    ) -> None:
        file = build_stored_file(
            db_session,
            get_backend(),
            make_model(collection=shelf),
            filename="cube.stl",
            data=b"original",
        )

        response = client.get(f"{ROOT}/files/{_file_ref(link, file)}/download")

        assert response.content == b"original"
        assert "cube.stl" in response.headers["content-disposition"]

    def test_refuses_the_original_when_the_link_only_shows(
        self,
        client: TestClient,
        make_collection_share_link,
        shelf: Collection,
        owner: User,
        make_model,
        make_file,
    ) -> None:
        link = make_collection_share_link(shelf, owner, token=TOKEN)
        file = make_file(make_model(collection=shelf), filename="cube.stl")

        response = client.get(f"{ROOT}/files/{_file_ref(link, file)}/download")

        assert (response.status_code, response.json()) == (
            403,
            {"detail": "download_disabled"},
        )


class TestManageCollectionLinks:
    def test_creates_a_link_that_opens(
        self, client: TestClient, member: User, headers_for, shelf: Collection
    ) -> None:
        created = client.post(
            f"/api/v1/collections/{shelf.id}/shares",
            json={"expires_in_days": 3},
            headers=headers_for(member),
        )

        body = created.json()
        assert created.status_code == 200, created.text
        assert body["url"] == f"/share/collection/{body['token']}"
        assert (body["allow_download"], body["allow_requests"]) == (False, False)
        opened = client.get(f"/api/v1/shared-collections/{body['token']}")
        assert opened.json()["name"] == "Workshop"

    def test_stores_only_the_digest_of_the_token(
        self,
        client: TestClient,
        db_session: Session,
        member: User,
        headers_for,
        shelf: Collection,
    ) -> None:
        body = client.post(
            f"/api/v1/collections/{shelf.id}/shares",
            json={},
            headers=headers_for(member),
        ).json()

        row = db_session.get(ShareLink, body["id"])
        assert row is not None
        assert body["token"] not in row.model_dump_json()

    def test_needs_edit_access(
        self, client: TestClient, make_user, grant_role, headers_for, shelf: Collection
    ) -> None:
        viewer = make_user("viewer")
        grant_role(viewer, shelf, CollectionRole.VIEW)

        response = client.post(
            f"/api/v1/collections/{shelf.id}/shares",
            json={},
            headers=headers_for(viewer),
        )

        assert response.status_code == 403

    def test_needs_edit_access_to_every_subcollection(
        self,
        client: TestClient,
        make_user,
        grant_role,
        headers_for,
        shelf: Collection,
        make_collection,
    ) -> None:
        editor = make_user("editor")
        grant_role(editor, shelf, CollectionRole.EDIT, include_descendants=False)
        make_collection("Below", parent=shelf)

        whole = client.post(
            f"/api/v1/collections/{shelf.id}/shares",
            json={"include_descendants": True},
            headers=headers_for(editor),
        )
        alone = client.post(
            f"/api/v1/collections/{shelf.id}/shares",
            json={"include_descendants": False},
            headers=headers_for(editor),
        )

        assert (whole.status_code, whole.json()["detail"]) == (
            403,
            "subcollection_share_denied",
        )
        assert alone.status_code == 200

    def test_needs_a_login(self, client: TestClient, shelf: Collection) -> None:
        response = client.post(f"/api/v1/collections/{shelf.id}/shares", json={})

        assert response.status_code == 401

    @pytest.mark.parametrize("days", [0, 366])
    def test_bounds_the_expiry(
        self,
        client: TestClient,
        member: User,
        headers_for,
        shelf: Collection,
        days: int,
    ) -> None:
        response = client.post(
            f"/api/v1/collections/{shelf.id}/shares",
            json={"expires_in_days": days},
            headers=headers_for(member),
        )

        assert response.status_code == 422

    def test_lists_links_without_tokens(
        self,
        client: TestClient,
        link: ShareLink,
        make_collection_share_link,
        owner: User,
        headers_for,
        shelf: Collection,
    ) -> None:
        make_collection_share_link(shelf, owner, token="ended", revoked=True)

        response = client.get(
            f"/api/v1/collections/{shelf.id}/shares", headers=headers_for(owner)
        )

        (listed,) = response.json()
        assert listed["id"] == link.id
        assert "token" not in listed

    def test_revokes_a_link_at_once(
        self,
        client: TestClient,
        link: ShareLink,
        owner: User,
        headers_for,
        shelf: Collection,
    ) -> None:
        response = client.delete(
            f"/api/v1/collections/{shelf.id}/shares/{link.id}",
            headers=headers_for(owner),
        )

        assert response.json()["is_active"] is False
        assert client.get(ROOT).status_code == 404

    def test_does_not_revoke_through_another_collection(
        self,
        client: TestClient,
        link: ShareLink,
        make_user,
        grant_role,
        headers_for,
        make_collection,
    ) -> None:
        stranger = make_user("stranger")
        own = make_collection("Own")
        grant_role(stranger, own, CollectionRole.ADMIN)

        response = client.delete(
            f"/api/v1/collections/{own.id}/shares/{link.id}",
            headers=headers_for(stranger),
        )

        assert response.status_code == 404
        assert client.get(ROOT).status_code == 200

    def test_is_not_revoked_by_the_model_route(
        self, client: TestClient, link: ShareLink, make_user, headers_for
    ) -> None:
        response = client.delete(
            f"/api/v1/shares/{link.id}", headers=headers_for(make_user("stranger"))
        )

        assert response.status_code == 404
        assert client.get(ROOT).status_code == 200


class TestRateLimit:
    def test_limits_one_address(
        self, client: TestClient, link: ShareLink, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.api import admission

        asked: list[tuple[Any, ...]] = []
        monkeypatch.setattr(
            admission, "admit", lambda *call: asked.append(call) or False
        )

        response = client.get(ROOT)

        assert response.status_code == 429
        assert asked == [("shared-collection", "testclient", 600, 60)]
