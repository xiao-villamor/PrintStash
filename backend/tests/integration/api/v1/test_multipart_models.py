"""Standalone multipart model API keeps Models addressable and reusable."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime

import httpx
import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    Document,
    File,
    FileRevisionStatus,
    FileType,
    MultipartModel,
    MultipartModelChoice,
    OwnedStorageObject,
    StorageDeleteIntent,
    StorageObjectState,
)
from app.modules.library import multipart_models
from app.modules.storage.storage_backend.contracts import StorageTier
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_deletion import (
    enqueue_owned_key,
    process_storage_delete_intents,
)
from tests.factories import (
    bearer,
    build_stored_file,
    grant_collection_role,
    store_owned_bytes,
)
from tests.factories.content import binary_stl, png


def _part_facts(part: dict) -> dict:
    """What an editor sends back to keep this part as it is."""
    return {
        "name": part["name"],
        "quantity": part["quantity"],
        "choices": [
            {"model_id": member["id"], "choice_id": member["choice_id"]}
            for member in part["models"]
        ],
    }


class TestMultipartModels:
    def test_composition_reads_scale_by_page(
        self,
        client,
        db_session,
        make_user,
        make_collection,
        make_model,
        make_multipart_model,
        make_multipart_part,
        make_document,
        sql_statements,
    ):
        viewer = make_user()
        shared, private = make_collection("Shared"), make_collection("Private")
        grant_collection_role(db_session, viewer, shared)
        headers = bearer(viewer)
        first = make_multipart_model("Primary", collection=shared)
        first_part = make_multipart_part(first)
        counts = {}
        readable, all_sets = [], [first.id]
        for i in range(24):
            group = make_multipart_model(
                f"Other {i}", collection=shared if i % 4 != 3 else private
            )
            part = make_multipart_part(group)
            model = make_model(
                f"Component {i:03d}", collection=shared if i % 3 else private
            )
            for parent, target in [(group, part), (first, first_part)]:
                db_session.add(
                    MultipartModelChoice(
                        multipart_model_id=parent.id,
                        multipart_part_id=target.id,
                        model_id=model.id,
                        sort_order=i,
                    )
                )
            db_session.commit()
            make_document(
                f"Guide {i}", multipart_model_id=first.id, collection_id=shared.id
            )
            if i % 4 != 3:
                all_sets.append(group.id)
            if i % 3:
                readable.append(model.id)
            if i not in (3, 23):
                continue
            url = "/api/v1/multipart-models"
            for entry in ("page", "detail", "candidates"):
                path = {
                    "page": url,
                    "detail": f"{url}/{first.id}",
                    "candidates": f"{url}/{first.id}/candidates",
                }[entry]
                with sql_statements.recording():
                    response = client.get(path, headers=headers)
                assert response.status_code == 200, response.text
                data = response.json()
                if entry == "page":
                    assert {r["id"] for r in data} == set(all_sets)
                    primary = next(r for r in data if r["id"] == first.id)
                    assert primary["model_count"] == primary["guide_count"] == i + 1
                    assert primary["member_model_ids"] == readable
                elif entry == "detail":
                    assert len(data["guides"]) == i + 1
                    assert [
                        m["id"] for m in data["parts"][0]["models"] if m["available"]
                    ] == readable
                else:
                    assert [r["id"] for r in data] == readable
                counts.setdefault(entry, []).append(sql_statements.count)
        assert all(small == large for small, large in counts.values()), counts

    def test_create_persists_initial_parts(
        self, client, auth_headers, make_model, make_collection
    ):
        collection = make_collection("Assembly destination")
        first, second = make_model("Base"), make_model("Lid")
        response = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={
                "name": "Selected assembly",
                "description": "Chosen before creating",
                "collection_id": collection.id,
                "parts": [
                    {"name": "Base", "choices": [{"model_id": first.id}]},
                    {"name": "Lid", "choices": [{"model_id": second.id}]},
                ],
            },
        )
        assert response.status_code == 201, response.text
        created = response.json()
        saved = client.get(
            f"/api/v1/multipart-models/{created['id']}", headers=auth_headers
        ).json()
        assert saved["description"] == "Chosen before creating"
        assert saved["collection_id"] == collection.id
        assert [
            (part["name"], part["quantity"], part["models"][0]["id"])
            for part in saved["parts"]
        ] == [
            ("Base", 1, first.id),
            ("Lid", 1, second.id),
        ]
        assert saved["part_count"] == 2
        assert (
            client.get(f"/api/v1/models/{first.id}", headers=auth_headers).json()[
                "collection_id"
            ]
            == first.collection_id
        )

    @pytest.mark.parametrize(
        "problem,code",
        [
            ("missing", "multipart_model_member_not_found"),
            ("duplicate", "multipart_model_duplicate_member"),
            ("trashed", "multipart_model_member_not_found"),
        ],
    )
    def test_create_rejects_invalid_initial_parts_atomically(
        self, client, auth_headers, make_model, db_session, problem, code
    ):
        member = make_model("Initial member")
        if problem == "trashed":
            member.deleted_at = utcnow()
            db_session.add(member)
            db_session.commit()
        ids = (
            [member.id, 99999999]
            if problem == "missing"
            else [member.id, member.id]
            if problem == "duplicate"
            else [member.id]
        )
        before = client.get("/api/v1/multipart-models", headers=auth_headers).json()
        response = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={
                "name": "Invalid selected assembly",
                "parts": [
                    {"name": f"Part {index}", "choices": [{"model_id": value}]}
                    for index, value in enumerate(ids)
                ],
            },
        )
        assert response.status_code == 400
        assert response.json()["detail"] == code
        assert (
            client.get("/api/v1/multipart-models", headers=auth_headers).json()
            == before
        )

    def test_create_rejects_unreadable_initial_member(
        self,
        client,
        auth_headers,
        make_model,
        make_collection,
        make_user,
        headers_for,
        grant_role,
    ):
        target = make_collection("Writable destination")
        private = make_collection("Private source")
        member = make_model("Hidden member", collection=private)
        user = make_user("assembly-creator")
        grant_role(user, target, CollectionRole.EDIT)
        before = client.get("/api/v1/multipart-models", headers=auth_headers).json()
        response = client.post(
            "/api/v1/multipart-models",
            headers=headers_for(user),
            json={
                "name": "Forbidden assembly",
                "collection_id": target.id,
                "parts": [{"name": "Hidden", "choices": [{"model_id": member.id}]}],
            },
        )
        assert response.status_code == 403
        assert response.json()["detail"] == "collection_permission_denied"
        assert (
            client.get("/api/v1/multipart-models", headers=auth_headers).json()
            == before
        )

    @pytest.mark.parametrize("model_id", [0, -1])
    @pytest.mark.parametrize("method", ["POST", "PUT"])
    def test_rejects_a_member_that_is_no_row_number(
        self, client, auth_headers, make_multipart_model, method, model_id
    ):
        url = "/api/v1/multipart-models"
        if method == "PUT":
            url += f"/{make_multipart_model().id}"

        response = client.request(
            method,
            url,
            json={"name": "Set", "parts": [{"name": "Leg", "model_ids": [model_id]}]},
            headers=auth_headers,
        )

        assert response.status_code == 422, response.text
        assert response.json()["detail"] == "request_validation_failed"

    def test_create_bounds_initial_parts(self, client, auth_headers):
        response = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={
                "name": "Too many pieces",
                "parts": [
                    {"name": f"Part {index}", "choices": [{"model_id": index + 1}]}
                    for index in range(101)
                ],
            },
        )
        assert response.status_code == 422

    def test_full_save_updates_metadata_with_composition_atomically(
        self, client, auth_headers, make_model
    ) -> None:
        member = make_model("Atomic member")
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Atomic assembly"},
        ).json()

        response = client.put(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={
                "name": "Saved assembly",
                "description": "A complete composition",
                "parts": [{"name": "Body", "choices": [{"model_id": member.id}]}],
            },
        )

        assert response.status_code == 200
        assert response.json()["name"] == "Saved assembly"
        assert response.json()["slug"] == "saved-assembly"
        assert response.json()["description"] == "A complete composition"
        assert response.json()["parts"][0]["models"][0]["id"] == member.id

    @pytest.mark.parametrize(
        "kept",
        [
            pytest.param([1, 2], id="first"),
            pytest.param([0, 2], id="middle"),
            pytest.param([0, 1], id="last"),
            pytest.param([2], id="all-but-the-last"),
            pytest.param([2, 0], id="first-of-a-reordered-set"),
            pytest.param([], id="every-part"),
        ],
    )
    @pytest.mark.parametrize("route", ["", "/parts"], ids=["full-save", "parts"])
    def test_removing_parts_keeps_the_choices_of_the_others(
        self, client, auth_headers, make_model, kept: list[int], route: str
    ) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={
                "name": "Lamp",
                "parts": [
                    {
                        "name": name,
                        "quantity": quantity,
                        "choices": [
                            {"model_id": make_model(f"{name} {finish}").id}
                            for finish in ("matte", "gloss")
                        ],
                    }
                    for quantity, name in enumerate(("Base", "Arm", "Shade"), start=1)
                ],
            },
        ).json()
        expected = [_part_facts(created["parts"][index]) for index in kept]
        url = f"/api/v1/multipart-models/{created['id']}"

        saved = client.put(
            f"{url}{route}", headers=auth_headers, json={"parts": expected}
        )

        assert saved.status_code == 200, saved.text
        read = client.get(url, headers=auth_headers).json()
        assert [_part_facts(part) for part in read["parts"]] == expected

    def test_merging_parts_keeps_the_choices_of_the_removed_one(
        self, client, auth_headers, make_model
    ) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={
                "name": "Lamp",
                "parts": [
                    {"name": name, "choices": [{"model_id": make_model(name).id}]}
                    for name in ("Base", "Shade")
                ],
            },
        ).json()
        base, shade = (_part_facts(part) for part in created["parts"])
        merged = base | {"choices": [*shade["choices"], *base["choices"]]}
        url = f"/api/v1/multipart-models/{created['id']}"

        saved = client.put(url, headers=auth_headers, json={"parts": [merged]})

        assert saved.status_code == 200, saved.text
        read = client.get(url, headers=auth_headers).json()
        assert [_part_facts(part) for part in read["parts"]] == [merged]

    def test_full_save_uses_selected_member_as_cover(
        self, client, auth_headers, db_session, make_model, make_file
    ) -> None:
        base = make_model("Cover base")
        handle = make_model("Cover handle")
        base_file = make_file(base, file_type=FileType.STL, filename="cover-base.stl")
        handle_file = make_file(
            handle, file_type=FileType.STL, filename="cover-handle.stl"
        )
        base.thumbnail_file_id = base_file.id
        handle.thumbnail_file_id = handle_file.id
        db_session.add(base)
        db_session.add(handle)
        db_session.commit()
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Cover assembly"},
        ).json()

        response = client.put(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={
                "cover_model_id": handle.id,
                "parts": [
                    {"name": "Base", "choices": [{"model_id": base.id}]},
                    {"name": "Handle", "choices": [{"model_id": handle.id}]},
                ],
            },
        )

        assert response.status_code == 200, response.text
        assert response.json()["cover_model_id"] == handle.id
        assert response.json()["cover_thumbnail_url"] == (
            f"/api/v1/files/{handle_file.id}/thumbnail"
        )

    def test_full_save_uses_external_cover_image(self, client, auth_headers) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "External cover assembly"},
        ).json()
        cover_url = "https://images.example.test/assemblies/dragon.webp"

        response = client.put(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={"cover_image_url": cover_url, "parts": []},
        )

        assert response.status_code == 200, response.text
        assert response.json()["cover_image_url"] == cover_url
        assert response.json()["cover_thumbnail_url"] == cover_url

    def test_full_save_rejects_invalid_external_cover_image(
        self, client, auth_headers
    ) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Invalid external cover assembly"},
        ).json()

        response = client.put(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={"cover_image_url": "javascript:alert(1)", "parts": []},
        )

        assert response.status_code == 422, response.text

    def test_uploaded_private_cover_is_served_as_webp(
        self, client, auth_headers
    ) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Uploaded cover assembly"},
        ).json()

        uploaded = client.put(
            f"/api/v1/multipart-models/{created['id']}/cover",
            headers=auth_headers,
            files={"file": ("display.png", png(width=96, height=72), "image/png")},
        )

        assert uploaded.status_code == 200, uploaded.text
        assert uploaded.json()["cover_image_uploaded"] is True
        assert uploaded.json()["cover_image_url"] is None
        assert uploaded.json()["cover_thumbnail_url"].startswith(
            f"/api/v1/multipart-models/{created['id']}/cover/content?v="
        )
        assert client.get(uploaded.json()["cover_thumbnail_url"]).status_code == 401
        content = client.get(
            uploaded.json()["cover_thumbnail_url"], headers=auth_headers
        )
        assert content.status_code == 200, content.text
        assert content.headers["content-type"] == "image/webp"
        assert content.content.startswith(b"RIFF")

    def test_missing_uploaded_cover_content_is_reported(
        self, client, auth_headers
    ) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "No uploaded cover"},
        ).json()

        response = client.get(
            f"/api/v1/multipart-models/{created['id']}/cover/content",
            headers=auth_headers,
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "multipart_cover_not_found"

    def test_upload_cover_rejects_bytes_that_are_not_a_supported_image(
        self, client, auth_headers
    ) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Invalid uploaded cover assembly"},
        ).json()

        response = client.put(
            f"/api/v1/multipart-models/{created['id']}/cover",
            headers=auth_headers,
            files={"file": ("not-an-image.png", b"not an image", "image/png")},
        )

        assert response.status_code == 422, response.text
        assert response.json()["detail"] == "multipart_cover_invalid"
        detail = client.get(
            f"/api/v1/multipart-models/{created['id']}", headers=auth_headers
        )
        assert detail.json()["cover_image_uploaded"] is False

    def test_replacing_an_uploaded_cover_removes_the_previous_owned_blob(
        self, client, auth_headers, db_session
    ) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Replace uploaded cover"},
        ).json()
        first = client.put(
            f"/api/v1/multipart-models/{created['id']}/cover",
            headers=auth_headers,
            files={"file": ("first.png", png(width=8, height=8), "image/png")},
        )
        assert first.status_code == 200, first.text
        first_url = first.json()["cover_thumbnail_url"]
        aggregate = db_session.get(MultipartModel, created["id"])
        assert aggregate is not None
        db_session.refresh(aggregate)
        assert aggregate.cover_filename is not None
        backend = get_backend()
        first_key = backend.multipart_model_cover_key(
            created["id"], aggregate.cover_filename
        )
        assert backend.exists(first_key)

        second = client.put(
            f"/api/v1/multipart-models/{created['id']}/cover",
            headers=auth_headers,
            files={"file": ("second.png", png(width=9, height=9), "image/png")},
        )

        assert second.status_code == 200, second.text
        assert second.json()["cover_image_uploaded"] is True
        assert second.json()["cover_thumbnail_url"] != first_url
        assert not backend.exists(first_key)

    def test_external_cover_replacement_removes_the_uploaded_blob(
        self, client, auth_headers, db_session
    ) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Replace upload with URL"},
        ).json()
        uploaded = client.put(
            f"/api/v1/multipart-models/{created['id']}/cover",
            headers=auth_headers,
            files={"file": ("private.png", png(width=8, height=8), "image/png")},
        )
        assert uploaded.status_code == 200, uploaded.text
        aggregate = db_session.get(MultipartModel, created["id"])
        assert aggregate is not None
        db_session.refresh(aggregate)
        assert aggregate.cover_filename is not None
        backend = get_backend()
        uploaded_key = backend.multipart_model_cover_key(
            created["id"], aggregate.cover_filename
        )
        assert backend.exists(uploaded_key)
        cover_url = "https://images.example.test/assemblies/replacement.webp"

        response = client.patch(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={"cover_image_url": cover_url},
        )

        assert response.status_code == 200, response.text
        assert response.json()["cover_image_url"] == cover_url
        assert response.json()["cover_image_uploaded"] is False
        assert response.json()["cover_thumbnail_url"] == cover_url
        assert not backend.exists(uploaded_key)

    def test_removing_uploaded_cover_restores_the_member_thumbnail_fallback(
        self, client, auth_headers, db_session, make_model, make_file
    ) -> None:
        member = make_model("Fallback cover member")
        member_file = make_file(
            member, file_type=FileType.STL, filename="fallback-cover.stl"
        )
        member.thumbnail_file_id = member_file.id
        db_session.add(member)
        db_session.commit()
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Removable uploaded cover"},
        ).json()
        saved = client.put(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={
                "cover_model_id": member.id,
                "parts": [{"name": "Body", "choices": [{"model_id": member.id}]}],
            },
        )
        assert saved.status_code == 200, saved.text
        uploaded = client.put(
            f"/api/v1/multipart-models/{created['id']}/cover",
            headers=auth_headers,
            files={"file": ("custom.png", png(), "image/png")},
        )
        assert uploaded.status_code == 200, uploaded.text

        removed = client.delete(
            f"/api/v1/multipart-models/{created['id']}/cover",
            headers=auth_headers,
        )

        assert removed.status_code == 200, removed.text
        assert removed.json()["cover_image_uploaded"] is False
        assert removed.json()["cover_thumbnail_url"] == (
            f"/api/v1/files/{member_file.id}/thumbnail"
        )

    def test_upload_cover_rejects_a_collection_viewer(
        self,
        client,
        auth_headers,
        make_collection,
        make_user,
        headers_for,
        grant_role,
    ) -> None:
        collection = make_collection("Read-only uploaded cover")
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Protected uploaded cover", "collection_id": collection.id},
        ).json()
        viewer = make_user("multipart-cover-viewer")
        grant_role(viewer, collection, CollectionRole.VIEW)

        response = client.put(
            f"/api/v1/multipart-models/{created['id']}/cover",
            headers=headers_for(viewer),
            files={"file": ("private.png", png(), "image/png")},
        )

        assert response.status_code == 403
        assert response.json()["detail"] == "collection_permission_denied"

    def test_full_save_rejects_cover_outside_composition(
        self, client, auth_headers, make_model
    ) -> None:
        member = make_model("Cover member")
        outsider = make_model("Cover outsider")
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Invalid cover assembly"},
        ).json()

        response = client.put(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={
                "cover_model_id": outsider.id,
                "parts": [{"name": "Body", "choices": [{"model_id": member.id}]}],
            },
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "multipart_cover_requires_member"

    def test_full_save_clears_removed_legacy_cover(
        self, client, auth_headers, make_model
    ) -> None:
        first = make_model("Original cover")
        replacement = make_model("Replacement member")
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Changing cover assembly"},
        ).json()
        saved = client.put(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={
                "cover_model_id": first.id,
                "parts": [{"name": "Body", "choices": [{"model_id": first.id}]}],
            },
        )
        assert saved.status_code == 200, saved.text

        response = client.put(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={
                "parts": [{"name": "Body", "choices": [{"model_id": replacement.id}]}]
            },
        )

        assert response.status_code == 200, response.text
        assert response.json()["cover_model_id"] is None

    def test_full_save_moves_aggregate_to_collection(
        self, client, auth_headers, make_collection
    ) -> None:
        collection = make_collection("Organised sets")
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Unsorted assembly"},
        ).json()

        response = client.put(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={"collection_id": collection.id, "parts": []},
        )

        assert response.status_code == 200, response.text
        assert response.json()["collection_id"] == collection.id
        assert response.json()["collection"] == collection.path

    def test_full_save_moves_aggregate_to_vault(
        self, client, auth_headers, make_collection
    ) -> None:
        collection = make_collection("Temporary sets")
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Filed assembly", "collection_id": collection.id},
        ).json()

        response = client.put(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={"collection_id": None, "parts": []},
        )

        assert response.status_code == 200, response.text
        assert response.json()["collection_id"] is None
        assert response.json()["collection"] is None

    def test_full_save_rejects_missing_target_collection_atomically(
        self, client, auth_headers
    ) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Stable collection assembly"},
        ).json()

        response = client.put(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={
                "name": "Must not persist",
                "description": "Must not persist",
                "collection_id": 99_999_999,
                "parts": [],
            },
        )

        assert response.status_code == 404, response.text
        current = client.get(
            f"/api/v1/multipart-models/{created['id']}", headers=auth_headers
        ).json()
        assert current["name"] == "Stable collection assembly"
        assert current["description"] is None
        assert current["collection_id"] is None

    def test_full_save_rejects_invalid_member_without_partial_metadata_change(
        self, client, auth_headers, make_model
    ) -> None:
        member = make_model("Stable atomic member")
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Stable atomic assembly"},
        ).json()
        aggregate_id = created["id"]
        assert (
            client.put(
                f"/api/v1/multipart-models/{aggregate_id}",
                headers=auth_headers,
                json={
                    "name": "Before failed save",
                    "parts": [{"name": "Body", "choices": [{"model_id": member.id}]}],
                },
            ).status_code
            == 200
        )

        failed = client.put(
            f"/api/v1/multipart-models/{aggregate_id}",
            headers=auth_headers,
            json={
                "name": "Must not persist",
                "description": "Must not persist",
                "parts": [{"name": "Body", "choices": [{"model_id": 99999999}]}],
            },
        )

        assert failed.status_code == 400
        current = client.get(
            f"/api/v1/multipart-models/{aggregate_id}", headers=auth_headers
        ).json()
        assert current["name"] == "Before failed save"
        assert current["description"] is None
        assert current["parts"][0]["models"][0]["id"] == member.id

    def test_create_rejects_missing_collection(self, client, auth_headers) -> None:
        response = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Missing collection", "collection_id": 99999999},
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "collection_not_found"

    def test_create_rejects_whitespace_name(self, client, auth_headers) -> None:
        response = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "   "},
        )

        assert response.status_code == 422

    def test_create_rejects_duplicate_slug(self, client, auth_headers) -> None:
        first = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Same slug"},
        )
        second = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Same-slug"},
        )

        assert first.status_code == 201
        assert second.status_code == 409
        assert second.json()["detail"] == "multipart_model_slug_exists"

    def test_create_maps_slug_integrity_race_to_conflict(
        self, client, auth_headers, monkeypatch
    ) -> None:
        def fail_commit(_session: Session) -> None:
            raise IntegrityError("insert", {}, RuntimeError("duplicate"))

        monkeypatch.setattr(Session, "commit", fail_commit)
        response = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Raced slug"},
        )

        assert response.status_code == 409
        assert response.json()["detail"] == "multipart_model_slug_exists"

    def test_creates_empty_multipart_model(self, client, auth_headers) -> None:
        response = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Broom holder"},
        )

        assert response.status_code == 201
        assert response.json()["parts"] == []

    def test_composes_reusable_models_without_hiding_library_members(
        self, client, auth_headers, make_model
    ) -> None:
        base = make_model("Base")
        handle = make_model("Handle")
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Broom holder"},
        )
        assert aggregate.status_code == 201
        aggregate_id = aggregate.json()["id"]

        composed = client.put(
            f"/api/v1/multipart-models/{aggregate_id}/parts",
            headers=auth_headers,
            json={
                "parts": [
                    {"name": "Base", "model_ids": [base.id]},
                    {"name": "Handle", "model_ids": [handle.id]},
                ]
            },
        )
        assert composed.status_code == 200
        assert composed.json()["model_count"] == 2
        assert [part["name"] for part in composed.json()["parts"]] == [
            "Base",
            "Handle",
        ]

        library = client.get("/api/v1/models", headers=auth_headers)
        assert library.status_code == 200
        assert {item["name"] for item in library.json()} >= {
            "Base",
            "Handle",
        }

        second = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Broom holder variant"},
        )
        assert second.status_code == 201
        reused = client.put(
            f"/api/v1/multipart-models/{second.json()['id']}/parts",
            headers=auth_headers,
            json={"parts": [{"name": "Base", "model_ids": [base.id]}]},
        )
        assert reused.status_code == 200

    def test_alternatives_report_each_model_file_counts(
        self, client, auth_headers, make_model, make_file
    ) -> None:
        base = make_model("Base")
        short = make_model("Short handle")
        long = make_model("Long handle")
        make_file(base, file_type=FileType.STL, filename="base.stl")
        make_file(short, file_type=FileType.STL, filename="short.stl")
        make_file(short, file_type=FileType.GCODE, filename="short.gcode")
        make_file(long, file_type=FileType.STL, filename="long.stl")
        response = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Handle assembly"},
        )
        aggregate_id = response.json()["id"]
        response = client.put(
            f"/api/v1/multipart-models/{aggregate_id}/parts",
            headers=auth_headers,
            json={
                "parts": [
                    {"name": "Base", "model_ids": [base.id]},
                    {"name": "Handle", "model_ids": [short.id, long.id]},
                ]
            },
        )
        assert response.status_code == 200
        handle = response.json()["parts"][1]["models"]
        assert [
            (item["name"], item["source_file_count"], item["gcode_revision_count"])
            for item in handle
        ] == [
            ("Short handle", 1, 1),
            ("Long handle", 1, 0),
        ]

    def test_a_member_counts_its_validated_gcode_apart(
        self, client, auth_headers, make_model, make_file
    ) -> None:
        member = make_model("Mixed revisions")
        for status in (
            None,
            FileRevisionStatus.NEEDS_TEST,
            FileRevisionStatus.KNOWN_GOOD,
        ):
            make_file(member, file_type=FileType.GCODE, status=status)
        make_file(
            member,
            file_type=FileType.GCODE,
            status=FileRevisionStatus.KNOWN_GOOD,
            trashed=True,
        )

        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={
                "name": "Validated set",
                "parts": [{"name": "Base", "choices": [{"model_id": member.id}]}],
            },
        )

        assert created.status_code == 201, created.text
        [shown] = created.json()["parts"][0]["models"]
        assert shown["gcode_revision_count"] == 3
        assert shown["known_good_revision_count"] == 1

    def test_metadata_patch_is_returned_by_searchable_list(
        self, client, auth_headers
    ) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Original name"},
        )
        created_updated_at = datetime.fromisoformat(created.json()["updated_at"])
        aggregate_id = created.json()["id"]
        patched = client.patch(
            f"/api/v1/multipart-models/{aggregate_id}",
            headers=auth_headers,
            json={"name": "Renamed assembly", "description": "Two pieces"},
        )
        assert patched.status_code == 200
        assert patched.json()["description"] == "Two pieces"
        assert datetime.fromisoformat(patched.json()["updated_at"]) > created_updated_at
        listed = client.get("/api/v1/multipart-models?q=Renamed", headers=auth_headers)
        assert [item["id"] for item in listed.json()] == [aggregate_id]

    def test_lists_names_outside_ascii_in_any_case(
        self, client, auth_headers, make_multipart_model
    ) -> None:
        group = make_multipart_model("Корпус робота")
        make_multipart_model("Крышка")

        listed = client.get(
            "/api/v1/multipart-models", params={"q": "корпус"}, headers=auth_headers
        )

        assert [item["id"] for item in listed.json()] == [group.id]

    def test_offers_candidates_outside_ascii_in_any_case(
        self, client, auth_headers, make_multipart_model, make_model
    ) -> None:
        group = make_multipart_model("Assembly")
        wheel = make_model("Колесо")
        make_model("Крышка")

        response = client.get(
            f"/api/v1/multipart-models/{group.id}/candidates",
            params={"q": "колесо"},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert [item["id"] for item in response.json()] == [wheel.id]

    def test_patch_moves_the_set_into_a_collection(
        self, client, auth_headers, make_collection
    ) -> None:
        collection = make_collection("Patch destination")
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Loose assembly"},
        ).json()

        response = client.patch(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={"collection_id": collection.id},
        )

        assert response.status_code == 200, response.text
        assert response.json()["collection_id"] == collection.id
        assert response.json()["collection"] == collection.path
        assert response.json()["name"] == "Loose assembly"

    def test_patch_moves_the_set_to_the_vault(
        self, client, auth_headers, make_collection
    ) -> None:
        collection = make_collection("Patch source")
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Filed assembly", "collection_id": collection.id},
        ).json()

        response = client.patch(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={"collection_id": None},
        )

        assert response.status_code == 200, response.text
        assert response.json()["collection_id"] is None
        assert response.json()["collection"] is None

    def test_patch_without_a_collection_keeps_the_set_in_place(
        self, client, auth_headers, make_collection
    ) -> None:
        collection = make_collection("Patch stays")
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Stay put", "collection_id": collection.id},
        ).json()

        response = client.patch(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={"description": "Renamed elsewhere"},
        )

        assert response.status_code == 200, response.text
        assert response.json()["collection_id"] == collection.id

    def test_patch_rejects_a_missing_destination(self, client, auth_headers) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Nowhere to go"},
        ).json()

        response = client.patch(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={"collection_id": 999_999},
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "collection_not_found"

    def test_patch_rejects_a_destination_the_caller_cannot_edit(
        self,
        client,
        auth_headers,
        make_collection,
        make_user,
        headers_for,
        grant_role,
    ) -> None:
        source = make_collection("Editable source")
        target = make_collection("Read-only destination")
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Guarded move", "collection_id": source.id},
        ).json()
        editor = make_user("multipart-mover")
        grant_role(editor, source, CollectionRole.EDIT)
        grant_role(editor, target, CollectionRole.VIEW)

        response = client.patch(
            f"/api/v1/multipart-models/{created['id']}",
            headers=headers_for(editor),
            json={"collection_id": target.id},
        )

        assert response.status_code == 403
        assert response.json()["detail"] == "collection_permission_denied"
        unchanged = client.get(
            f"/api/v1/multipart-models/{created['id']}", headers=auth_headers
        )
        assert unchanged.json()["collection_id"] == source.id

    def test_patch_rejects_whitespace_name(self, client, auth_headers) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Patch name"},
        )
        response = client.patch(
            f"/api/v1/multipart-models/{created.json()['id']}",
            headers=auth_headers,
            json={"name": "   "},
        )

        assert response.status_code == 422
        assert response.json()["detail"] == "name_required"

    def test_patch_same_name_preserves_slug(self, client, auth_headers) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Stable name"},
        ).json()
        response = client.patch(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={"name": "Stable name"},
        )

        assert response.status_code == 200
        assert response.json()["slug"] == created["slug"]

    def test_patch_allows_a_name_change_with_the_same_slug(
        self, client, auth_headers
    ) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Stable punctuation"},
        ).json()

        response = client.patch(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={"name": "Stable-punctuation"},
        )

        assert response.status_code == 200
        assert response.json()["slug"] == created["slug"]

    def test_patch_rejects_duplicate_slug(self, client, auth_headers) -> None:
        first = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "First slug"},
        ).json()
        second = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Second slug"},
        ).json()
        response = client.patch(
            f"/api/v1/multipart-models/{second['id']}",
            headers=auth_headers,
            json={"name": first["name"]},
        )

        assert response.status_code == 409
        assert response.json()["detail"] == "multipart_model_slug_exists"

    def test_patch_maps_slug_integrity_race_to_conflict(
        self, client, auth_headers, monkeypatch
    ) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Patch race"},
        ).json()

        def fail_commit(_session: Session) -> None:
            raise IntegrityError("update", {}, RuntimeError("duplicate"))

        monkeypatch.setattr(Session, "commit", fail_commit)
        response = client.patch(
            f"/api/v1/multipart-models/{created['id']}",
            headers=auth_headers,
            json={"name": "Patch race renamed"},
        )

        assert response.status_code == 409
        assert response.json()["detail"] == "multipart_model_slug_exists"

    def test_parts_integrity_race_maps_to_invalid_request(
        self, client, auth_headers, monkeypatch
    ) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Parts race"},
        ).json()

        def fail_replace(*_args, **_kwargs):
            raise IntegrityError("insert", {}, RuntimeError("duplicate"))

        monkeypatch.setattr(multipart_models, "replace_parts", fail_replace)
        response = client.put(
            f"/api/v1/multipart-models/{created['id']}/parts",
            headers=auth_headers,
            json={"parts": []},
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "multipart_parts_invalid"

    def test_get_unknown_aggregate_returns_not_found(
        self, client, auth_headers
    ) -> None:
        response = client.get("/api/v1/multipart-models/99999999", headers=auth_headers)

        assert response.status_code == 404
        assert response.json()["detail"] == "multipart_model_not_found"

    def test_root_direct_filter_only_returns_root_aggregates(
        self, client, auth_headers, make_collection
    ) -> None:
        collection = make_collection("Scoped")
        root = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Root assembly"},
        ).json()
        nested = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Nested assembly", "collection_id": collection.id},
        ).json()

        listed = client.get(
            "/api/v1/multipart-models?direct=true", headers=auth_headers
        )

        assert {item["id"] for item in listed.json()} == {root["id"]}
        assert nested["id"] not in {item["id"] for item in listed.json()}

    def test_list_paginates_visible_sets_by_descending_id_on_ties(
        self,
        client,
        make_collection,
        make_user,
        grant_role,
        headers_for,
        make_multipart_model,
    ) -> None:
        viewer = make_user()
        shared = make_collection("Shared assemblies")
        grant_role(viewer, shared, CollectionRole.VIEW)
        stamp = utcnow()
        first = make_multipart_model("Alpha", collection=shared, updated_at=stamp)
        private = make_collection("Private assemblies")
        make_multipart_model("Hidden", collection=private, updated_at=stamp)
        last = make_multipart_model("Zulu", collection=shared, updated_at=stamp)

        headers = headers_for(viewer)
        for offset, expected in enumerate([last.id, first.id]):
            response = client.get(
                "/api/v1/multipart-models",
                params={"limit": 1, "offset": offset},
                headers=headers,
            )
            assert response.status_code == 200, response.text
            assert [item["id"] for item in response.json()] == [expected]

    def test_list_reports_only_readable_member_ids(
        self,
        client,
        auth_headers,
        make_collection,
        make_model,
        make_user,
        headers_for,
        grant_role,
    ) -> None:
        visible = make_collection("Readable multipart members")
        hidden = make_collection("Hidden multipart members")
        body = make_model("Readable body", collection=visible)
        accessory = make_model("Hidden accessory", collection=hidden)
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Scoped figure", "collection_id": visible.id},
        ).json()
        client.put(
            f"/api/v1/multipart-models/{aggregate['id']}/parts",
            headers=auth_headers,
            json={
                "parts": [
                    {"name": "Body", "model_ids": [body.id]},
                    {"name": "Accessory", "model_ids": [accessory.id]},
                ]
            },
        )
        viewer = make_user("multipart-member-list-viewer")
        grant_role(viewer, visible, CollectionRole.VIEW)

        response = client.get("/api/v1/multipart-models", headers=headers_for(viewer))

        assert response.status_code == 200, response.text
        assert response.json()[0]["member_model_ids"] == [body.id]

    def test_replace_tags_is_idempotent(self, client, auth_headers) -> None:
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Tagged figure"},
        ).json()

        client.put(
            f"/api/v1/multipart-models/{aggregate['id']}/tags",
            headers=auth_headers,
            json={"tags": ["Fantasy", "fantasy", " Display "]},
        )
        response = client.put(
            f"/api/v1/multipart-models/{aggregate['id']}/tags",
            headers=auth_headers,
            json={"tags": ["Display", "Fantasy"]},
        )

        assert response.status_code == 200, response.text
        assert response.json()["tags"] == ["Display", "Fantasy"]

    def test_tag_filter_matches_multipart_tags(self, client, auth_headers) -> None:
        matched = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Tagged display piece"},
        ).json()
        client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Untagged tool"},
        )
        client.put(
            f"/api/v1/multipart-models/{matched['id']}/tags",
            headers=auth_headers,
            json={"tags": ["Display"]},
        )

        response = client.get(
            "/api/v1/multipart-models?tag=display", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert [item["id"] for item in response.json()] == [matched["id"]]

    def test_star_marks_multipart_model_as_favorite(self, client, auth_headers) -> None:
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Favourite figure"},
        ).json()

        response = client.put(
            f"/api/v1/multipart-models/{aggregate['id']}/star",
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json() == {
            "multipart_model_id": aggregate["id"],
            "starred": True,
        }
        detail = client.get(
            f"/api/v1/multipart-models/{aggregate['id']}", headers=auth_headers
        )
        assert detail.json()["starred"] is True

    def test_favorites_filter_returns_starred_multipart_models(
        self, client, auth_headers
    ) -> None:
        starred = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Starred set"},
        ).json()
        client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Plain set"},
        )
        client.put(
            f"/api/v1/multipart-models/{starred['id']}/star",
            headers=auth_headers,
        )

        response = client.get(
            "/api/v1/multipart-models?favorites=true", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert [item["id"] for item in response.json()] == [starred["id"]]
        assert response.json()[0]["starred"] is True

    def test_unstar_removes_multipart_model_from_favorites(
        self, client, auth_headers
    ) -> None:
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Temporary favourite"},
        ).json()
        client.put(
            f"/api/v1/multipart-models/{aggregate['id']}/star",
            headers=auth_headers,
        )

        response = client.delete(
            f"/api/v1/multipart-models/{aggregate['id']}/star",
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["starred"] is False
        favorites = client.get(
            "/api/v1/multipart-models?favorites=true", headers=auth_headers
        )
        assert favorites.json() == []

    def test_tags_on_a_set_do_not_change_its_members(
        self, client, auth_headers, make_model, make_tag, tag_model
    ) -> None:
        member = make_model("Independently tagged component")
        component_tag = make_tag("Component")
        tag_model(member, component_tag)
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Independently tagged set"},
        ).json()
        client.put(
            f"/api/v1/multipart-models/{aggregate['id']}/parts",
            headers=auth_headers,
            json={"parts": [{"name": "Body", "model_ids": [member.id]}]},
        )

        tagged_set = client.put(
            f"/api/v1/multipart-models/{aggregate['id']}/tags",
            headers=auth_headers,
            json={"tags": ["Display"]},
        )
        tagged_member = client.get(f"/api/v1/models/{member.id}", headers=auth_headers)

        assert tagged_set.status_code == 200, tagged_set.text
        assert tagged_set.json()["tags"] == ["Display"]
        assert tagged_member.status_code == 200, tagged_member.text
        assert tagged_member.json()["tags"] == ["Component"]

    def test_tag_edit_rejects_viewer(
        self,
        client,
        auth_headers,
        make_collection,
        make_user,
        headers_for,
        grant_role,
    ) -> None:
        collection = make_collection("Read-only multipart tags")
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Protected tags", "collection_id": collection.id},
        ).json()
        viewer = make_user("multipart-tag-viewer")
        grant_role(viewer, collection, CollectionRole.VIEW)

        response = client.put(
            f"/api/v1/multipart-models/{aggregate['id']}/tags",
            headers=headers_for(viewer),
            json={"tags": ["Secret"]},
        )

        assert response.status_code == 403
        assert response.json()["detail"] == "collection_permission_denied"

    def test_labels_a_listed_set_with_its_collections_names(
        self, client, auth_headers, make_collection, make_multipart_model
    ) -> None:
        parts = make_collection("Parts")
        make_multipart_model(
            "Kit", collection=make_collection("Wall Kits", parent=parts)
        )

        response = client.get("/api/v1/multipart-models", headers=auth_headers)

        assert response.json()[0]["collection_label"] == "Parts/Wall Kits", (
            response.text
        )

    def test_user_without_collection_access_sees_no_aggregates_or_candidates(
        self, client, auth_headers, make_collection, make_user, headers_for
    ) -> None:
        collection = make_collection("Private aggregate")
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Private assembly", "collection_id": collection.id},
        ).json()
        user = make_user("no-multipart-access")
        headers = headers_for(user)

        listed = client.get("/api/v1/multipart-models", headers=headers)
        candidates = client.get(
            f"/api/v1/multipart-models/{aggregate['id']}/candidates",
            headers=headers,
        )

        assert listed.status_code == 200
        assert listed.json() == []
        assert candidates.status_code == 403

    def test_create_rejects_viewer_for_collection(
        self, client, auth_headers, make_collection, make_user, headers_for, grant_role
    ) -> None:
        collection = make_collection("Viewer create collection")
        viewer = make_user("multipart-create-viewer")
        grant_role(viewer, collection, CollectionRole.VIEW)

        before = client.get("/api/v1/multipart-models", headers=auth_headers).json()
        response = client.post(
            "/api/v1/multipart-models",
            headers=headers_for(viewer),
            json={"name": "Denied assembly", "collection_id": collection.id},
        )

        assert response.status_code == 403
        assert response.json()["detail"] == "collection_permission_denied"
        after = client.get("/api/v1/multipart-models", headers=auth_headers).json()
        assert after == before

    def test_patch_rejects_viewer_for_aggregate(
        self, client, auth_headers, make_collection, make_user, headers_for, grant_role
    ) -> None:
        collection = make_collection("Viewer patch collection")
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Protected patch assembly", "collection_id": collection.id},
        ).json()
        viewer = make_user("multipart-patch-viewer")
        grant_role(viewer, collection, CollectionRole.VIEW)

        response = client.patch(
            f"/api/v1/multipart-models/{aggregate['id']}",
            headers=headers_for(viewer),
            json={"name": "Must not rename", "description": "Must not persist"},
        )

        assert response.status_code == 403
        assert response.json()["detail"] == "collection_permission_denied"
        current = client.get(
            f"/api/v1/multipart-models/{aggregate['id']}", headers=auth_headers
        ).json()
        assert current["name"] == "Protected patch assembly"
        assert current["description"] is None

    def test_save_rejects_viewer_for_aggregate(
        self,
        client,
        auth_headers,
        make_collection,
        make_model,
        make_user,
        headers_for,
        grant_role,
    ) -> None:
        collection = make_collection("Viewer save collection")
        member = make_model("Protected save member")
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Protected save assembly", "collection_id": collection.id},
        ).json()
        assert (
            client.put(
                f"/api/v1/multipart-models/{aggregate['id']}",
                headers=auth_headers,
                json={
                    "parts": [{"name": "Body", "choices": [{"model_id": member.id}]}]
                },
            ).status_code
            == 200
        )
        viewer = make_user("multipart-save-viewer")
        grant_role(viewer, collection, CollectionRole.VIEW)

        response = client.put(
            f"/api/v1/multipart-models/{aggregate['id']}",
            headers=headers_for(viewer),
            json={
                "name": "Must not rename",
                "parts": [],
            },
        )

        assert response.status_code == 403
        assert response.json()["detail"] == "collection_permission_denied"
        current = client.get(
            f"/api/v1/multipart-models/{aggregate['id']}", headers=auth_headers
        ).json()
        assert current["name"] == "Protected save assembly"
        assert current["parts"][0]["name"] == "Body"
        assert current["parts"][0]["models"][0]["id"] == member.id

    def test_save_rejects_viewer_for_target_collection(
        self,
        client,
        auth_headers,
        make_collection,
        make_user,
        headers_for,
        grant_role,
    ) -> None:
        source = make_collection("Editable source sets")
        target = make_collection("View-only target sets")
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Protected move", "collection_id": source.id},
        ).json()
        editor = make_user("multipart-target-viewer")
        grant_role(editor, source, CollectionRole.EDIT)
        grant_role(editor, target, CollectionRole.VIEW)

        response = client.put(
            f"/api/v1/multipart-models/{aggregate['id']}",
            headers=headers_for(editor),
            json={"collection_id": target.id, "parts": []},
        )

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "collection_permission_denied"
        current = client.get(
            f"/api/v1/multipart-models/{aggregate['id']}", headers=auth_headers
        ).json()
        assert current["collection_id"] == source.id

    def test_delete_rejects_viewer_for_aggregate(
        self, client, auth_headers, make_collection, make_user, headers_for, grant_role
    ) -> None:
        collection = make_collection("Viewer delete collection")
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Protected delete assembly", "collection_id": collection.id},
        ).json()
        viewer = make_user("multipart-delete-viewer")
        grant_role(viewer, collection, CollectionRole.VIEW)

        response = client.delete(
            f"/api/v1/multipart-models/{aggregate['id']}",
            headers=headers_for(viewer),
        )

        assert response.status_code == 403
        assert response.json()["detail"] == "collection_permission_denied"
        current = client.get(
            f"/api/v1/multipart-models/{aggregate['id']}", headers=auth_headers
        )
        assert current.status_code == 200
        assert current.json()["name"] == "Protected delete assembly"

    def test_candidates_filter_by_collection_access(
        self,
        client,
        auth_headers,
        make_model,
        make_collection,
        make_user,
        headers_for,
        grant_role,
    ) -> None:
        visible = make_collection("Candidate visible")
        hidden = make_collection("Candidate hidden")
        visible_model = make_model("Visible candidate", collection=visible)
        hidden_model = make_model("Hidden candidate", collection=hidden)
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Candidate scope", "collection_id": visible.id},
        ).json()
        viewer = make_user("candidate-viewer")
        grant_role(viewer, visible, CollectionRole.VIEW)

        response = client.get(
            f"/api/v1/multipart-models/{aggregate['id']}/candidates",
            headers=headers_for(viewer),
        )

        assert response.status_code == 200
        ids = {item["id"] for item in response.json()}
        assert visible_model.id in ids
        assert hidden_model.id not in ids

    def test_blank_candidate_query_keeps_candidates_visible(
        self, client, auth_headers, make_model
    ) -> None:
        member = make_model("Blank query candidate")
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Blank query assembly"},
        ).json()

        candidates = client.get(
            f"/api/v1/multipart-models/{aggregate['id']}/candidates?q=%20%20",
            headers=auth_headers,
        )

        assert member.id in {item["id"] for item in candidates.json()}

    def test_service_candidates_returns_empty_for_user_without_collections(
        self, db_session, make_user
    ) -> None:
        user = make_user("no-candidate-collections")

        assert multipart_models.candidates(db_session, user) == []

    def test_duplicate_member_rejection_keeps_existing_composition(
        self, client, auth_headers, make_model
    ) -> None:
        first = make_model("First")
        second = make_model("Second")
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Stable assembly"},
        )
        aggregate_id = created.json()["id"]
        valid = {"parts": [{"name": "Main", "model_ids": [first.id]}]}
        assert (
            client.put(
                f"/api/v1/multipart-models/{aggregate_id}/parts",
                headers=auth_headers,
                json=valid,
            ).status_code
            == 200
        )
        invalid = client.put(
            f"/api/v1/multipart-models/{aggregate_id}/parts",
            headers=auth_headers,
            json={
                "parts": [
                    {"name": "Main", "model_ids": [first.id]},
                    {"name": "Other", "model_ids": [first.id, second.id]},
                ]
            },
        )
        assert invalid.status_code == 400
        assert (
            client.get(
                f"/api/v1/multipart-models/{aggregate_id}", headers=auth_headers
            ).json()["parts"][0]["models"][0]["id"]
            == first.id
        )

    def test_duplicate_part_name_is_rejected(
        self, client, auth_headers, make_model
    ) -> None:
        first = make_model("First")
        second = make_model("Second")
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Duplicate names"},
        )
        response = client.put(
            f"/api/v1/multipart-models/{created.json()['id']}/parts",
            headers=auth_headers,
            json={
                "parts": [
                    {"name": "Handle", "model_ids": [first.id]},
                    {"name": " handle ", "model_ids": [second.id]},
                ]
            },
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "multipart_part_name_duplicate"

    def test_missing_member_is_rejected(self, client, auth_headers) -> None:
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Missing member"},
        )
        response = client.put(
            f"/api/v1/multipart-models/{created.json()['id']}/parts",
            headers=auth_headers,
            json={"parts": [{"name": "Part", "model_ids": [99999999]}]},
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "multipart_model_member_not_found"

    def test_candidates_include_a_model_reused_by_another_aggregate(
        self, client, auth_headers, make_model
    ) -> None:
        member = make_model("Reusable member")
        first = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "First assembly"},
        )
        assert (
            client.put(
                f"/api/v1/multipart-models/{first.json()['id']}/parts",
                headers=auth_headers,
                json={"parts": [{"name": "Shared", "model_ids": [member.id]}]},
            ).status_code
            == 200
        )
        second = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Second assembly"},
        )
        candidates = client.get(
            f"/api/v1/multipart-models/{second.json()['id']}/candidates",
            headers=auth_headers,
        )
        assert member.id in {item["id"] for item in candidates.json()}

    def test_collection_filter_respects_direct_scope(
        self, client, auth_headers, make_collection
    ) -> None:
        workshop = make_collection("Workshop")
        handles = make_collection("Handles", parent=workshop)
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Nested assembly", "collection_id": handles.id},
        )
        aggregate_id = created.json()["id"]

        descendants = client.get(
            "/api/v1/multipart-models?collection=workshop", headers=auth_headers
        ).json()
        direct_parent = client.get(
            "/api/v1/multipart-models?collection=workshop&direct=true",
            headers=auth_headers,
        ).json()
        direct_child = client.get(
            "/api/v1/multipart-models?collection=workshop/handles&direct=true",
            headers=auth_headers,
        ).json()

        assert aggregate_id in {item["id"] for item in descendants}
        assert aggregate_id not in {item["id"] for item in direct_parent}
        assert aggregate_id in {item["id"] for item in direct_child}

    def test_inaccessible_member_is_redacted(
        self,
        client,
        auth_headers,
        db_session,
        make_model,
        make_file,
        make_collection,
        make_user,
        headers_for,
        grant_role,
    ) -> None:
        visible = make_collection("Visible")
        hidden = make_collection("Hidden")
        member = make_model("Private member", collection=hidden)
        source_file = make_file(member, filename="private-legacy-option.stl")
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Redacted assembly", "collection_id": visible.id},
        )
        assert (
            client.put(
                f"/api/v1/multipart-models/{aggregate.json()['id']}/parts",
                headers=auth_headers,
                json={"parts": [{"name": "Part", "model_ids": [member.id]}]},
            ).status_code
            == 200
        )
        owner_detail = client.get(
            f"/api/v1/multipart-models/{aggregate.json()['id']}",
            headers=auth_headers,
        ).json()
        choice = db_session.get(
            MultipartModelChoice,
            owner_detail["parts"][0]["models"][0]["choice_id"],
        )
        assert choice is not None
        choice.label = "Private legacy filename"
        choice.source_file_id = source_file.id
        db_session.add(choice)
        db_session.commit()
        viewer = make_user("multipart-viewer")
        grant_role(viewer, visible, CollectionRole.VIEW)
        detail = client.get(
            f"/api/v1/multipart-models/{aggregate.json()['id']}",
            headers=headers_for(viewer),
        )
        redacted = detail.json()["parts"][0]["models"][0]
        assert redacted == {
            "id": member.id,
            "choice_id": redacted["choice_id"],
            "legacy_label": None,
            "source_file_id": None,
            "name": None,
            "slug": None,
            "thumbnail_url": None,
            "source_file_count": 0,
            "gcode_revision_count": 0,
            "known_good_revision_count": 0,
            "available": False,
        }

    def test_editor_can_echo_redacted_choice_without_model_access(
        self,
        client,
        auth_headers,
        make_model,
        make_collection,
        make_user,
        headers_for,
        grant_role,
    ) -> None:
        visible = make_collection("Redacted edit aggregate")
        hidden = make_collection("Redacted edit member")
        member = make_model("Redacted editable member", collection=hidden)
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Redacted editable assembly", "collection_id": visible.id},
        ).json()
        assert (
            client.put(
                f"/api/v1/multipart-models/{aggregate['id']}/parts",
                headers=auth_headers,
                json={"parts": [{"name": "Part", "model_ids": [member.id]}]},
            ).status_code
            == 200
        )

        editor = make_user("redacted-composition-editor")
        grant_role(editor, visible, CollectionRole.EDIT)
        editor_headers = headers_for(editor)
        detail = client.get(
            f"/api/v1/multipart-models/{aggregate['id']}", headers=editor_headers
        ).json()
        redacted = detail["parts"][0]["models"][0]

        saved = client.put(
            f"/api/v1/multipart-models/{aggregate['id']}",
            headers=editor_headers,
            json={
                "name": detail["name"],
                "description": detail["description"],
                "parts": [
                    {
                        "name": "Part",
                        "choices": [
                            {"model_id": member.id, "choice_id": redacted["choice_id"]}
                        ],
                    }
                ],
            },
        )

        assert saved.status_code == 200
        assert (
            saved.json()["parts"][0]["models"][0]["choice_id"] == redacted["choice_id"]
        )

    def test_redacted_editor_cannot_add_guessed_choice(
        self,
        client,
        auth_headers,
        make_model,
        make_collection,
        make_user,
        headers_for,
        grant_role,
    ) -> None:
        visible = make_collection("Guessed choice aggregate")
        hidden = make_collection("Guessed choice member")
        member = make_model("Guessed private member", collection=hidden)
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Guessed choice assembly", "collection_id": visible.id},
        ).json()
        editor = make_user("guessed-choice-editor")
        grant_role(editor, visible, CollectionRole.EDIT)

        response = client.put(
            f"/api/v1/multipart-models/{aggregate['id']}",
            headers=headers_for(editor),
            json={
                "parts": [
                    {
                        "name": "Part",
                        "choices": [{"model_id": member.id, "choice_id": 42424242}],
                    }
                ]
            },
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "multipart_choice_not_found"

    def test_choice_from_another_aggregate_is_rejected(
        self, client, auth_headers, make_model
    ) -> None:
        member = make_model("Foreign choice member")
        first = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "First choice assembly"},
        ).json()
        assert (
            client.put(
                f"/api/v1/multipart-models/{first['id']}/parts",
                headers=auth_headers,
                json={
                    "parts": [{"name": "Part", "choices": [{"model_id": member.id}]}]
                },
            ).status_code
            == 200
        )
        choice_id = client.get(
            f"/api/v1/multipart-models/{first['id']}", headers=auth_headers
        ).json()["parts"][0]["models"][0]["choice_id"]
        second = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Second choice assembly"},
        ).json()

        response = client.put(
            f"/api/v1/multipart-models/{second['id']}",
            headers=auth_headers,
            json={
                "parts": [
                    {
                        "name": "Part",
                        "choices": [{"model_id": member.id, "choice_id": choice_id}],
                    }
                ]
            },
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "multipart_choice_not_found"

    def test_edit_requires_read_access_to_every_selected_model(
        self,
        client,
        auth_headers,
        make_model,
        make_collection,
        make_user,
        headers_for,
        grant_role,
    ) -> None:
        editable = make_collection("Editable assemblies")
        private = make_collection("Private members")
        member = make_model("Private choice", collection=private)
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Protected assembly", "collection_id": editable.id},
        )
        editor = make_user("multipart-editor")
        grant_role(editor, editable, CollectionRole.EDIT)

        denied = client.put(
            f"/api/v1/multipart-models/{aggregate.json()['id']}/parts",
            headers=headers_for(editor),
            json={"parts": [{"name": "Part", "model_ids": [member.id]}]},
        )

        assert denied.status_code == 403
        assert denied.json()["detail"] == "collection_permission_denied"
        assert (
            client.get(
                f"/api/v1/multipart-models/{aggregate.json()['id']}",
                headers=auth_headers,
            ).json()["parts"]
            == []
        )

    def test_trashed_member_is_redacted_without_removing_the_grouping(
        self, client, auth_headers, make_model, db_session
    ) -> None:
        member = make_model("Restorable choice")
        aggregate = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Restorable assembly"},
        )
        aggregate_id = aggregate.json()["id"]
        assert (
            client.put(
                f"/api/v1/multipart-models/{aggregate_id}/parts",
                headers=auth_headers,
                json={"parts": [{"name": "Part", "model_ids": [member.id]}]},
            ).status_code
            == 200
        )
        member.deleted_at = utcnow()
        db_session.add(member)
        db_session.commit()

        detail = client.get(
            f"/api/v1/multipart-models/{aggregate_id}", headers=auth_headers
        ).json()

        assert detail["parts"][0]["models"][0]["available"] is False
        assert detail["part_count"] == 1

    @pytest.mark.parametrize("read", ["detail", "list"])
    def test_counts_available_parts_apart_from_the_total(
        self, client, auth_headers, db_session, make_model, read
    ) -> None:
        models = [make_model(name) for name in ("Base", "Lid", "Hinge")]
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={
                "name": "Box",
                "parts": [
                    {"name": model.name, "choices": [{"model_id": model.id}]}
                    for model in models
                ],
            },
        )
        assert created.status_code == 201, created.text

        def counts() -> tuple[int, int]:
            path = f"/{created.json()['id']}" if read == "detail" else ""
            body = client.get(
                f"/api/v1/multipart-models{path}", headers=auth_headers
            ).json()
            item = body if read == "detail" else body[0]
            return item["available_part_count"], item["part_count"]

        before = counts()
        trashed = client.delete(f"/api/v1/models/{models[1].id}", headers=auth_headers)
        assert trashed.status_code < 300, trashed.text
        withdrawn = counts()
        restored = client.post(
            f"/api/v1/models/{models[1].id}/restore", headers=auth_headers
        )
        assert restored.status_code < 300, restored.text

        assert [before, withdrawn, counts()] == [(3, 3), (2, 3), (3, 3)]

    def test_a_part_with_one_usable_choice_stays_available(
        self, client, auth_headers, make_model
    ) -> None:
        kept, removed = make_model("Kept"), make_model("Removed")
        client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={
                "name": "Choices",
                "parts": [
                    {
                        "name": "Panel",
                        "choices": [{"model_id": kept.id}, {"model_id": removed.id}],
                    }
                ],
            },
        )
        client.delete(f"/api/v1/models/{removed.id}", headers=auth_headers)

        listed = client.get("/api/v1/multipart-models", headers=auth_headers).json()

        assert listed[0]["available_part_count"] == 1

    def test_delete_preserves_member_files(
        self, client, auth_headers, make_model, make_file, db_session
    ) -> None:
        member = make_model("Persistent member")
        file_row = make_file(member, file_type=FileType.STL, filename="member.stl")
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Disposable grouping"},
        )
        aggregate_id = created.json()["id"]
        assert (
            client.put(
                f"/api/v1/multipart-models/{aggregate_id}/parts",
                headers=auth_headers,
                json={"parts": [{"name": "Part", "model_ids": [member.id]}]},
            ).status_code
            == 200
        )
        assert (
            client.delete(
                f"/api/v1/multipart-models/{aggregate_id}", headers=auth_headers
            ).status_code
            == 204
        )
        assert db_session.get(File, file_row.id) is not None
        assert member.id in {
            item["id"]
            for item in client.get("/api/v1/models", headers=auth_headers).json()
        }

    def test_trash_preserves_guide_links(
        self, client, auth_headers, db_session
    ) -> None:
        aggregate_id = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={"name": "Documented grouping"},
        ).json()["id"]
        guide = client.post(
            "/api/v1/documents/upload",
            data={"multipart_model_id": str(aggregate_id)},
            files={"file": ("assembly.md", b"# Assembly", "text/markdown")},
            headers=auth_headers,
        ).json()

        response = client.delete(
            f"/api/v1/multipart-models/{aggregate_id}", headers=auth_headers
        )

        assert response.status_code == 204
        db_session.expire_all()
        preserved = db_session.get(Document, guide["id"])
        assert preserved is not None
        assert preserved.multipart_model_id == aggregate_id
        assert (
            client.get(
                f"/api/v1/documents/{guide['id']}", headers=auth_headers
            ).status_code
            == 200
        )

    def test_candidates_browse_collection_descendants(
        self, client, auth_headers, make_collection, make_model, make_multipart_model
    ):
        parent = make_collection("Miniatures")
        child = make_collection("Bases", parent=parent)
        own = make_model("Body", collection=parent)
        nested = make_model("Base", collection=child)
        make_model("Unrelated")
        aggregate = make_multipart_model("Kit")

        response = client.get(
            f"/api/v1/multipart-models/{aggregate.id}/candidates",
            headers=auth_headers,
            params={"collection": parent.path},
        )

        assert response.status_code == 200, response.text
        assert {item["id"] for item in response.json()} == {own.id, nested.id}

    def test_candidates_browse_direct_collection_members(
        self, client, auth_headers, make_collection, make_model, make_multipart_model
    ):
        parent = make_collection("Miniatures")
        child = make_collection("Bases", parent=parent)
        own = make_model("Body", collection=parent)
        make_model("Base", collection=child)
        aggregate = make_multipart_model("Kit")

        response = client.get(
            f"/api/v1/multipart-models/{aggregate.id}/candidates",
            headers=auth_headers,
            params={"collection": parent.path, "direct": True},
        )

        assert response.status_code == 200, response.text
        assert [item["id"] for item in response.json()] == [own.id]

    def test_candidates_browse_uncollected_models(
        self, client, auth_headers, make_collection, make_model, make_multipart_model
    ):
        own = make_model("Loose model")
        make_model("Filed model", collection=make_collection("Miniatures"))
        aggregate = make_multipart_model("Kit")

        response = client.get(
            f"/api/v1/multipart-models/{aggregate.id}/candidates",
            headers=auth_headers,
            params={"direct": True},
        )

        assert response.status_code == 200, response.text
        assert [item["id"] for item in response.json()] == [own.id]

    def test_candidates_search_within_collection(
        self, client, auth_headers, make_collection, make_model, make_multipart_model
    ):
        collection = make_collection("Miniatures")
        own = make_model("Dragon base", collection=collection)
        make_model("Dragon body")
        make_model("Knight", collection=collection)
        aggregate = make_multipart_model("Kit")

        response = client.get(
            f"/api/v1/multipart-models/{aggregate.id}/candidates",
            headers=auth_headers,
            params={"collection": collection.path, "q": "dragon"},
        )

        assert response.status_code == 200, response.text
        assert [item["id"] for item in response.json()] == [own.id]

    def test_candidates_paginate_equal_names_stably(
        self, client, auth_headers, make_model, make_multipart_model
    ):
        first = make_model("Base")
        second = make_model("Base")
        aggregate = make_multipart_model("Kit")

        page = client.get(
            f"/api/v1/multipart-models/{aggregate.id}/candidates",
            headers=auth_headers,
            params={"limit": 1, "offset": 1},
        )

        assert page.status_code == 200, page.text
        assert [item["id"] for item in page.json()] == [second.id]
        assert first.id != second.id

    def test_candidates_reject_negative_offset(
        self, client, auth_headers, make_multipart_model
    ):
        aggregate = make_multipart_model("Kit")

        response = client.get(
            f"/api/v1/multipart-models/{aggregate.id}/candidates",
            headers=auth_headers,
            params={"offset": -1},
        )

        assert response.status_code == 422, response.text

    def test_candidates_do_not_expose_inaccessible_collection(
        self,
        client,
        make_collection,
        make_model,
        make_multipart_model,
        make_user,
        headers_for,
        grant_role,
    ):
        visible = make_collection("Visible")
        hidden = make_collection("Hidden")
        make_model("Secret", collection=hidden)
        aggregate = make_multipart_model("Kit", collection=visible)
        viewer = make_user("viewer")
        grant_role(viewer, visible, CollectionRole.VIEW)

        response = client.get(
            f"/api/v1/multipart-models/{aggregate.id}/candidates",
            headers=headers_for(viewer),
            params={"collection": hidden.path},
        )

        assert response.status_code == 200, response.text
        assert response.json() == []

    def test_candidates_exclude_trashed_models(
        self, client, auth_headers, make_model, make_collection, make_multipart_model
    ):
        collection = make_collection("Miniatures")
        make_model("Trashed", collection=collection, trashed=True)
        aggregate = make_multipart_model("Kit")

        response = client.get(
            f"/api/v1/multipart-models/{aggregate.id}/candidates",
            headers=auth_headers,
            params={"collection": collection.path},
        )

        assert response.status_code == 200, response.text
        assert response.json() == []

    def test_candidates_unknown_collection_is_empty(
        self, client, auth_headers, make_model, make_multipart_model
    ):
        make_model("Visible")
        aggregate = make_multipart_model("Kit")

        response = client.get(
            f"/api/v1/multipart-models/{aggregate.id}/candidates",
            headers=auth_headers,
            params={"collection": "missing"},
        )

        assert response.status_code == 200, response.text
        assert response.json() == []

    def test_candidates_offset_past_last_page_is_empty(
        self, client, auth_headers, make_model, make_multipart_model
    ):
        make_model("Base")
        aggregate = make_multipart_model("Kit")

        response = client.get(
            f"/api/v1/multipart-models/{aggregate.id}/candidates",
            headers=auth_headers,
            params={"offset": 100},
        )

        assert response.status_code == 200, response.text
        assert response.json() == []

    def test_candidates_treat_collection_underscores_literally(
        self, client, auth_headers, make_model, make_collection, make_multipart_model
    ):
        parent = make_collection("a_b")
        nested = make_collection("Bases", parent=parent)
        other_parent = make_collection("axb")
        other_child = make_collection("Other", parent=other_parent)
        own = make_model("Base", collection=nested)
        make_model("Unrelated", collection=other_child)
        aggregate = make_multipart_model("Kit")

        response = client.get(
            f"/api/v1/multipart-models/{aggregate.id}/candidates",
            headers=auth_headers,
            params={"collection": parent.path},
        )

        assert response.status_code == 200, response.text
        assert [item["id"] for item in response.json()] == [own.id]


class TestCoverUploadExecution:
    @pytest.mark.asyncio
    async def test_owns_upload_sessions(
        self, app, db_session, auth_headers, make_multipart_model
    ):
        from threading import get_ident

        from app.db.session import get_session_factory, override_session_factory
        from tests.fakes.thread_sessions import ThreadBoundSessionFactory

        aggregate = make_multipart_model("Cover boundary")
        factory = ThreadBoundSessionFactory(db_session.get_bind())
        previous = get_session_factory()
        override_session_factory(factory)
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.put(
                    f"/api/v1/multipart-models/{aggregate.id}/cover",
                    headers=auth_headers,
                    files={
                        "file": ("display.png", png(width=96, height=72), "image/png")
                    },
                )
        finally:
            override_session_factory(previous)
        assert response.status_code == 200, response.text
        assert factory.opened_count > 0
        assert factory.active_count == 0
        assert get_ident() not in factory.thread_ids

    @pytest.mark.asyncio
    async def test_keeps_health_responsive_during_publication(
        self, app, auth_headers, make_multipart_model, monkeypatch
    ):
        aggregate = make_multipart_model("Cover boundary")
        loop = asyncio.get_running_loop()
        observations = []
        from app.modules.library import multipart_covers

        publish = multipart_covers.prepare_bytes
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:

            def delayed_publication(*args, **kwargs):
                health = asyncio.run_coroutine_threadsafe(
                    client.get("/api/v1/health"), loop
                )
                try:
                    observations.append(health.result(timeout=2).status_code)
                except TimeoutError:
                    health.cancel()
                    observations.append(None)
                return publish(*args, **kwargs)

            monkeypatch.setattr(multipart_covers, "prepare_bytes", delayed_publication)
            response = await client.put(
                f"/api/v1/multipart-models/{aggregate.id}/cover",
                headers=auth_headers,
                files={"file": ("display.png", png(width=96, height=72), "image/png")},
            )
        assert response.status_code == 200, response.text
        assert observations == [200]


class TestUploadedCoverRetirement:
    """Probed NAS filesystems reclaim retired covers through a checked quarantine."""

    @pytest.fixture
    def fs_kind(self) -> str:
        return "local"

    @pytest.fixture
    def cover(
        self,
        fs_kind,
        client,
        auth_headers,
        make_multipart_model,
        db_session,
        local_storage,
        monkeypatch,
    ) -> tuple[int, str]:
        from app.modules.storage.storage_backend import probes

        monkeypatch.setattr(probes, "detect_fs_kind", lambda _path: fs_kind)
        backend = get_backend()
        backend.ensure_setup()
        aggregate = make_multipart_model("Cover retirement")
        response = client.put(
            f"/api/v1/multipart-models/{aggregate.id}/cover",
            headers=auth_headers,
            files={"file": ("cover.png", png(width=8, height=8), "image/png")},
        )
        assert response.status_code == 200, response.text
        db_session.refresh(aggregate)
        assert aggregate.id is not None
        assert aggregate.cover_filename is not None
        key = backend.multipart_model_cover_key(aggregate.id, aggregate.cover_filename)
        return aggregate.id, key

    @pytest.fixture(params=["purge", "remove", "replace", "patch", "save"])
    def change(
        self, request, client, auth_headers, cover
    ) -> Callable[[], httpx.Response]:
        model_id, _key = cover
        path = f"/api/v1/multipart-models/{model_id}"

        if request.param == "purge":
            assert client.delete(path, headers=auth_headers).status_code == 204

        def execute():
            if request.param == "purge":
                return client.delete(
                    path + "/purge?confirm_storage_risk=true", headers=auth_headers
                )
            if request.param == "remove":
                return client.delete(path + "/cover", headers=auth_headers)
            if request.param == "replace":
                return client.put(
                    path + "/cover",
                    headers=auth_headers,
                    files={"file": ("new.png", png(width=9, height=9), "image/png")},
                )
            payload = {"cover_image_url": "https://images.example.test/cover.webp"}
            if request.param == "save":
                return client.put(
                    path, headers=auth_headers, json={**payload, "parts": []}
                )
            return client.patch(path, headers=auth_headers, json=payload)

        return execute

    def test_retires_a_verified_cover(self, cover, change, db_session):
        model_id, key = cover
        response = change()
        assert response.status_code in (200, 204), response.text
        db_session.expire_all()
        proof = db_session.exec(
            select(OwnedStorageObject).where(OwnedStorageObject.key == key)
        ).one()
        intent = db_session.exec(
            select(StorageDeleteIntent).where(StorageDeleteIntent.key == key)
        ).one()
        assert proof.state is StorageObjectState.RETIRING
        assert intent.resource_kind == "multipart_model_cover"
        assert intent.resource_id == str(model_id)
        assert intent.sha256 == proof.sha256
        backend = get_backend()
        assert backend.capabilities.tier is StorageTier.VERIFIED
        assert intent.status == "completed"
        assert not backend.exists(key)

    @pytest.mark.parametrize("fs_kind", ["unknown", "network"])
    def test_reclaims_a_guarded_cover(self, cover, change, db_session):
        model_id, key = cover
        response = change()
        assert response.status_code in (200, 204), response.text
        db_session.expire_all()
        proof = db_session.exec(
            select(OwnedStorageObject).where(OwnedStorageObject.key == key)
        ).one()
        intent = db_session.exec(
            select(StorageDeleteIntent).where(StorageDeleteIntent.key == key)
        ).one()
        assert proof.state is StorageObjectState.RETIRING
        assert intent.resource_kind == "multipart_model_cover"
        assert intent.resource_id == str(model_id)
        assert intent.sha256 == proof.sha256
        assert intent.authorization_mode == "guarded"
        assert intent.status == "completed"
        assert intent.last_error is None
        assert not get_backend().exists(key)
        assert process_storage_delete_intents().completed == 0

    @pytest.mark.parametrize("fs_kind", ["unknown", "network"])
    def test_deletes_after_removing_the_last_part(
        self,
        cover,
        client,
        auth_headers,
        make_model,
        make_file,
        db_session,
    ):
        model_id, key = cover
        member = make_model("Removed member")
        artifact = make_file(member, file_type=FileType.STL)
        path = f"/api/v1/multipart-models/{model_id}"
        parts = client.put(
            path + "/parts",
            headers=auth_headers,
            json={"parts": [{"name": "Part", "model_ids": [member.id]}]},
        )
        assert parts.status_code == 200, parts.text
        assert (
            client.delete(
                f"/api/v1/models/{member.id}", headers=auth_headers
            ).status_code
            == 204
        )
        assert (
            client.put(
                path + "/parts", headers=auth_headers, json={"parts": []}
            ).status_code
            == 200
        )

        deleted = client.delete(path, headers=auth_headers)

        assert deleted.status_code == 204, deleted.text
        assert client.get(path, headers=auth_headers).status_code == 404
        db_session.expire_all()
        assert db_session.get(File, artifact.id) is not None
        assert get_backend().exists(key)

    @pytest.mark.parametrize("fs_kind", ["local", "unknown"])
    @pytest.mark.parametrize(
        "problem", ["no_proof", "changed", "missing", "wrong_provider", "blocked"]
    )
    def test_refuses_unverifiable_ownership(
        self,
        cover,
        change,
        problem,
        db_session,
        client,
        auth_headers,
    ):
        from pathlib import Path

        model_id, key = cover
        proof = db_session.exec(
            select(OwnedStorageObject).where(OwnedStorageObject.key == key)
        ).one()
        if problem == "no_proof":
            db_session.delete(proof)
        elif problem == "changed":
            data = get_backend().read_bytes(key)
            Path(key).write_bytes(bytes([data[0] ^ 1]) + data[1:])
        elif problem == "missing":
            Path(key).unlink()
        elif problem == "wrong_provider":
            proof.provider_ref = "different-provider"
            db_session.add(proof)
        else:
            proof.state = StorageObjectState.BLOCKED
            db_session.add(proof)
        db_session.commit()

        response = change()

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "storage_ownership_unverified"
        db_session.expire_all()
        current = db_session.get(MultipartModel, model_id)
        assert current is not None
        assert current.cover_filename is not None
        assert get_backend().exists(key) is (problem != "missing")
        db_session.expire_all()
        assert (
            db_session.exec(
                select(StorageDeleteIntent).where(StorageDeleteIntent.key == key)
            ).first()
            is None
        )

    @pytest.mark.parametrize("fs_kind", ["unknown", "network"])
    def test_requires_a_hash_on_guarded_storage(self, cover, change, db_session):
        _model_id, key = cover
        proof = db_session.exec(
            select(OwnedStorageObject).where(OwnedStorageObject.key == key)
        ).one()
        proof.sha256 = None
        db_session.add(proof)
        db_session.commit()

        response = change()

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "storage_ownership_unverified"
        assert get_backend().exists(key)

    def test_keeps_verified_inode_checks(self, cover, change):
        from pathlib import Path

        _model_id, key = cover
        path = Path(key)
        replacement = path.with_suffix(".replacement")
        replacement.write_bytes(path.read_bytes())
        replacement.replace(path)

        response = change()

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "storage_ownership_unverified"
        assert path.exists()

    def test_trash_retains_owned_cover(self, cover, client, auth_headers, db_session):
        identifier, key = cover
        response = client.delete(
            f"/api/v1/multipart-models/{identifier}", headers=auth_headers
        )
        assert response.status_code == 204, response.text
        assert get_backend().exists(key)
        assert (
            db_session.exec(
                select(StorageDeleteIntent).where(StorageDeleteIntent.key == key)
            ).first()
            is None
        )

    def test_restored_cover_is_readable(self, cover, client, auth_headers):
        identifier, _key = cover
        path = f"/api/v1/multipart-models/{identifier}"
        assert client.delete(path, headers=auth_headers).status_code == 204
        assert client.post(path + "/restore", headers=auth_headers).status_code == 200
        response = client.get(path + "/cover/content", headers=auth_headers)
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("image/")

    def test_purge_removes_owned_cover(self, cover, client, auth_headers, db_session):
        identifier, key = cover
        path = f"/api/v1/multipart-models/{identifier}"
        backend = get_backend()
        blob = backend.direct_path(key)
        assert blob is not None
        assert blob.stat().st_size > 0
        unrelated = backend.blob_key("other-model", 1, "old.stl")
        store_owned_bytes(db_session, backend, unrelated, b"other cleanup")
        assert enqueue_owned_key(db_session, backend, unrelated)
        db_session.commit()
        assert client.delete(path, headers=auth_headers).status_code == 204
        assert blob.is_file()

        response = client.delete(path + "/purge", headers=auth_headers)

        assert response.status_code == 200, response.text
        assert response.json()["storage_completed"] == 1
        assert not blob.exists(), blob
        assert backend.read_bytes(unrelated) == b"other cleanup"

    @pytest.mark.parametrize("fs_kind", ["unknown", "network"])
    def test_purge_requires_guarded_storage_confirmation(
        self, cover, client, auth_headers
    ):
        identifier, key = cover
        path = f"/api/v1/multipart-models/{identifier}"
        assert client.delete(path, headers=auth_headers).status_code == 204
        response = client.delete(path + "/purge", headers=auth_headers)
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "storage_risk_confirmation_required"
        assert get_backend().exists(key)

    @pytest.mark.parametrize("fs_kind", ["unknown", "network"])
    def test_confirmed_purge_removes_guarded_cover_bytes(
        self, cover, client, auth_headers
    ):
        identifier, key = cover
        path = f"/api/v1/multipart-models/{identifier}"
        assert client.delete(path, headers=auth_headers).status_code == 204
        response = client.delete(
            path + "/purge?confirm_storage_risk=true", headers=auth_headers
        )
        assert response.status_code == 200, response.text
        assert response.json()["storage_cleanup_status"] == "completed"
        assert not get_backend().exists(key)


class TestMultipartTrash:
    def test_deleted_set_appears_in_trash(
        self, client, auth_headers, make_multipart_model
    ):
        aggregate = make_multipart_model("Recoverable set")
        response = client.delete(
            f"/api/v1/multipart-models/{aggregate.id}", headers=auth_headers
        )
        assert response.status_code == 204, response.text

        response = client.get("/api/v1/multipart-models/trash", headers=auth_headers)

        assert response.status_code == 200, response.text
        assert [row["id"] for row in response.json()] == [aggregate.id]

    @pytest.mark.parametrize(
        "path",
        ["/api/v1/multipart-models", "/api/v1/models/browse"],
        ids=["sets", "library"],
    )
    def test_hides_trashed_sets_from_browse(
        self, path, client, auth_headers, make_multipart_model
    ):
        aggregate = make_multipart_model("Hidden grouping", trashed=True)
        response = client.get(path, headers=auth_headers)
        assert response.status_code == 200, response.text
        assert aggregate.name not in response.text

    def test_trashed_detail_is_unavailable(
        self, client, auth_headers, make_multipart_model
    ):
        aggregate = make_multipart_model(trashed=True)
        response = client.get(
            f"/api/v1/multipart-models/{aggregate.id}", headers=auth_headers
        )
        assert response.status_code == 404, response.text

    def test_restore_recovers_part_choices(self, client, auth_headers, make_model):
        member = make_model()
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={
                "name": "Restore composition",
                "parts": [
                    {
                        "name": "Base",
                        "quantity": 2,
                        "choices": [{"model_id": member.id}],
                    }
                ],
            },
        ).json()
        path = f"/api/v1/multipart-models/{created['id']}"
        assert client.delete(path, headers=auth_headers).status_code == 204
        response = client.post(path + "/restore", headers=auth_headers)
        assert response.status_code == 200, response.text
        assert response.json()["parts"] == created["parts"]

    def test_restore_removes_set_from_trash(
        self, client, auth_headers, make_multipart_model
    ):
        aggregate = make_multipart_model(trashed=True)
        response = client.post(
            f"/api/v1/multipart-models/{aggregate.id}/restore", headers=auth_headers
        )
        assert response.status_code == 200, response.text
        assert (
            client.get("/api/v1/multipart-models/trash", headers=auth_headers).json()
            == []
        )

    def test_purge_preserves_member_files(
        self, client, auth_headers, make_model, db_session, local_storage
    ):
        member = make_model()
        backend = get_backend()
        payload = binary_stl()
        artifact = build_stored_file(db_session, backend, member, data=payload)
        created = client.post(
            "/api/v1/multipart-models",
            headers=auth_headers,
            json={
                "name": "Purge grouping",
                "parts": [{"name": "Base", "choices": [{"model_id": member.id}]}],
            },
        )
        assert created.status_code == 201, created.text
        path = f"/api/v1/multipart-models/{created.json()['id']}"
        assert client.delete(path, headers=auth_headers).status_code == 204

        response = client.delete(path + "/purge", headers=auth_headers)

        assert response.status_code == 200, response.text
        download = client.get(
            f"/api/v1/files/{artifact.id}/download", headers=auth_headers
        )
        assert download.status_code == 200, download.text
        assert download.content == payload

    def test_purge_detaches_guides(
        self, client, auth_headers, make_multipart_model, db_session
    ):
        aggregate = make_multipart_model()
        guide = client.post(
            "/api/v1/documents/upload",
            data={"multipart_model_id": str(aggregate.id)},
            files={"file": ("guide.md", b"# Guide", "text/markdown")},
            headers=auth_headers,
        ).json()
        path = f"/api/v1/multipart-models/{aggregate.id}"
        assert client.delete(path, headers=auth_headers).status_code == 204
        response = client.delete(path + "/purge", headers=auth_headers)
        assert response.status_code == 200, response.text
        db_session.expire_all()
        assert db_session.get(Document, guide["id"]).multipart_model_id is None
        assert (
            client.get(
                f"/api/v1/documents/{guide['id']}", headers=auth_headers
            ).status_code
            == 200
        )

    def test_purge_rejects_live_set(self, client, auth_headers, make_multipart_model):
        aggregate = make_multipart_model()
        response = client.delete(
            f"/api/v1/multipart-models/{aggregate.id}/purge", headers=auth_headers
        )
        assert response.status_code == 400, response.text

    def test_restore_rejects_claimed_purge(
        self, client, auth_headers, make_multipart_model
    ):
        aggregate = make_multipart_model(trashed=True, purge_token="claimed")
        response = client.post(
            f"/api/v1/multipart-models/{aggregate.id}/restore", headers=auth_headers
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "storage_cleanup_blocked"

    @pytest.mark.parametrize("action", ["restore", "purge"], ids=["restore", "purge"])
    def test_trash_command_requires_edit_permission(
        self,
        action,
        client,
        make_multipart_model,
        make_collection,
        make_user,
        grant_role,
        headers_for,
    ):
        folder = make_collection()
        viewer = make_user()
        grant_role(viewer, folder, CollectionRole.VIEW)
        aggregate = make_multipart_model(collection=folder, trashed=True)
        response = client.request(
            "POST" if action == "restore" else "DELETE",
            f"/api/v1/multipart-models/{aggregate.id}/{action}",
            headers=headers_for(viewer),
        )
        assert response.status_code == 403, response.text

    def test_trash_listing_hides_inaccessible_sets(
        self, client, make_multipart_model, make_collection, make_user, headers_for
    ):
        make_multipart_model(collection=make_collection(), trashed=True)
        response = client.get(
            "/api/v1/multipart-models/trash", headers=headers_for(make_user())
        )
        assert response.status_code == 200, response.text
        assert response.json() == []

    @pytest.mark.parametrize(
        "method,path",
        [("GET", "/trash"), ("POST", "/1/restore"), ("DELETE", "/1/purge")],
        ids=["list", "restore", "purge"],
    )
    def test_trash_requires_authentication(self, client, method, path):
        response = client.request(method, "/api/v1/multipart-models" + path)
        assert response.status_code == 401, response.text
