"""Design Versions over HTTP: the history, publishing a version, and activation.

A new version arrives through a resumable upload with purpose
``design_version``; the upload is checked when it is created, again when it
is finalized and once more when the Job applies it. Nothing here may switch
the active version except the activation request.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db.models import (
    CollectionRole,
    DesignSourceHash,
    DesignVersion,
    File,
    FileType,
    Model,
    ShareLink,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests._env import use_local_storage
from tests.factories import (
    build_design_version,
    build_file,
    build_model,
    content,
)
from tests.integration.api.v1._ingest_assertions import drain_work


def _start_upload(
    client: TestClient,
    headers: dict[str, str],
    model: Model,
    payload: bytes,
    *,
    filename: str = "bracket-v2.stl",
    **options,
):
    return client.post(
        "/api/v1/artifact-uploads",
        json={
            "purpose": "design_version",
            "target_role": "model_design_version",
            "target_id": str(model.id),
            "filename": filename,
            "media_type": "model/stl",
            "size_bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
            **options,
        },
        headers=headers,
    )


def _upload(
    client: TestClient,
    headers: dict[str, str],
    model: Model,
    payload: bytes,
    **options,
) -> dict:
    created = _start_upload(client, headers, model, payload, **options)
    assert created.status_code == 201, created.text
    upload_id = created.json()["id"]
    chunk = client.put(
        f"/api/v1/artifact-uploads/{upload_id}/chunks/0",
        params={
            "offset": 0,
            "length": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        },
        content=payload,
        headers=headers,
    )
    assert chunk.status_code == 200, chunk.text
    finalized = client.post(
        f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=headers
    )
    assert finalized.status_code == 200, finalized.text
    drain_work()
    return client.get(f"/api/v1/artifact-uploads/{upload_id}", headers=headers).json()


@pytest.fixture
def model_with_v1(db_session: Session, make_model) -> tuple[Model, DesignVersion]:
    model = make_model("Bracket")
    v1 = build_design_version(db_session, model, label="Original")
    build_file(db_session, model, design_version=v1, filename="bracket.stl")
    db_session.refresh(model)
    return model, v1


class TestPublishingAVersion:
    def test_publishes_a_version_without_changing_the_active_one(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        model_with_v1,
        tmp_path,
    ) -> None:
        use_local_storage(tmp_path)
        model, v1 = model_with_v1
        payload = content.binary_stl(triangles=30)

        upload = _upload(
            client,
            auth_headers,
            model,
            payload,
            parent_version_ids=[v1.id],
            version_label="Lighter",
            version_notes="Thinner walls",
        )

        assert upload["state"] == "completed", upload
        history = client.get(
            f"/api/v1/models/{model.id}/design-versions", headers=auth_headers
        ).json()
        newest, original = history["items"]
        assert (newest["number"], newest["label"], newest["notes"]) == (
            2,
            "Lighter",
            "Thinner walls",
        )
        assert [parent["id"] for parent in newest["parents"]] == [v1.id]
        assert history["active_design_version_id"] == v1.id
        assert original["is_active"] and not newest["is_active"]
        artifact = db_session.exec(
            select(File).where(File.sha256 == hashlib.sha256(payload).hexdigest())
        ).one()
        assert artifact.design_version_id == newest["id"]
        assert newest["primary_file_id"] == artifact.id

    def test_refuses_missing_parents_before_any_byte_is_sent(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        model_with_v1,
    ) -> None:
        model, _ = model_with_v1

        response = _start_upload(
            client, auth_headers, model, content.binary_stl(triangles=31)
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "design_version_parents_required"

    @pytest.mark.parametrize(
        "filename",
        ["plate.gcode", "plate.gcode.3mf", "plate.bgcode", "resin.ctb", "notes.pdf"],
    )
    def test_refuses_files_that_cannot_found_a_version(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        model_with_v1,
        filename: str,
    ) -> None:
        model, v1 = model_with_v1

        response = _start_upload(
            client,
            auth_headers,
            model,
            b"not geometry",
            filename=filename,
            parent_version_ids=[v1.id],
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "unsupported_file_type"

    def test_refuses_geometry_the_model_already_has(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        model_with_v1,
    ) -> None:
        model, v1 = model_with_v1
        existing = db_session.exec(
            select(File).where(File.design_version_id == v1.id)
        ).one()
        payload = b"duplicate geometry"
        existing.sha256 = hashlib.sha256(payload).hexdigest()
        db_session.add(
            DesignSourceHash(
                sha256=existing.sha256, model_id=model.id, design_version_id=v1.id
            )
        )
        db_session.commit()

        response = _start_upload(
            client, auth_headers, model, payload, parent_version_ids=[v1.id]
        )

        assert response.status_code == 409
        assert response.json()["detail"] == "design_version_duplicate"

    def test_a_viewer_cannot_publish_a_version(
        self,
        client: TestClient,
        db_session: Session,
        make_model,
        make_collection,
        make_user,
        headers_for,
        grant_role,
    ) -> None:
        shelf = make_collection("Shelf")
        model = make_model("Shared", collection=shelf)
        v1 = build_design_version(db_session, model)
        viewer = make_user()
        grant_role(viewer, shelf, CollectionRole.VIEW)

        response = _start_upload(
            client,
            headers_for(viewer),
            model,
            content.binary_stl(triangles=32),
            parent_version_ids=[v1.id],
        )

        assert response.status_code == 403

    def test_a_permission_revoked_before_the_job_runs_publishes_nothing(
        self,
        client: TestClient,
        db_session: Session,
        make_model,
        make_collection,
        make_user,
        headers_for,
        grant_role,
        tmp_path,
    ) -> None:
        from app.db.models import CollectionPermission

        use_local_storage(tmp_path)
        shelf = make_collection("Shelf")
        model = make_model("Shared", collection=shelf)
        v1 = build_design_version(db_session, model)
        editor = make_user()
        grant_role(editor, shelf, CollectionRole.EDIT)
        headers = headers_for(editor)
        payload = content.binary_stl(triangles=33)
        created = _start_upload(
            client, headers, model, payload, parent_version_ids=[v1.id]
        )
        upload_id = created.json()["id"]
        client.put(
            f"/api/v1/artifact-uploads/{upload_id}/chunks/0",
            params={
                "offset": 0,
                "length": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            },
            content=payload,
            headers=headers,
        )
        assert (
            client.post(
                f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=headers
            ).status_code
            == 200
        )
        for revoked in db_session.exec(
            select(CollectionPermission).where(
                CollectionPermission.user_id == editor.id
            )
        ).all():
            db_session.delete(revoked)
        db_session.commit()

        drain_work()

        assert db_session.exec(
            select(DesignVersion).where(DesignVersion.model_id == model.id)
        ).all() == [v1]
        assert not db_session.exec(
            select(File).where(File.sha256 == hashlib.sha256(payload).hexdigest())
        ).all()


class TestRevisionTargets:
    def test_a_revision_upload_must_name_its_version_when_there_are_several(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        model_with_v1,
    ) -> None:
        model, v1 = model_with_v1
        build_design_version(db_session, model, parents=(v1,))
        payload = content.gcode(marker="which version")
        base = {
            "purpose": "revision",
            "target_role": "model_revision",
            "target_id": str(model.id),
            "filename": "plate.gcode",
            "size_bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }

        missing = client.post(
            "/api/v1/artifact-uploads", json=base, headers=auth_headers
        )
        named = client.post(
            "/api/v1/artifact-uploads",
            json=base | {"design_version_id": v1.id},
            headers=auth_headers,
        )

        assert missing.status_code == 400
        assert missing.json()["detail"] == "design_version_required"
        assert named.status_code == 201, named.text

    def test_the_direct_revision_endpoint_targets_the_named_version(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        model_with_v1,
        tmp_path,
    ) -> None:
        use_local_storage(tmp_path)
        model, v1 = model_with_v1
        v2 = build_design_version(db_session, model, parents=(v1,))

        response = client.post(
            f"/api/v1/models/{model.id}/gcode-revisions",
            files={"file": ("v2.gcode", content.gcode(marker="v2"), "text/plain")},
            data={"design_version_id": str(v2.id)},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        [gcode] = [
            row for row in response.json()["files"] if row["file_type"] == "gcode"
        ]
        assert gcode["design_version_id"] == v2.id
        assert gcode["is_recommended"] is True
        assert response.json()["active_design_version_id"] == v1.id


class TestActivation:
    def test_a_second_activation_from_the_old_state_is_refused(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        model_with_v1,
    ) -> None:
        model, v1 = model_with_v1
        v2 = build_design_version(db_session, model, parents=(v1,))

        first = client.post(
            f"/api/v1/models/{model.id}/design-versions/{v2.id}/activate",
            json={"expected_active_version_id": v1.id},
            headers=auth_headers,
        )
        stale = client.post(
            f"/api/v1/models/{model.id}/design-versions/{v1.id}/activate",
            json={"expected_active_version_id": v1.id},
            headers=auth_headers,
        )

        assert first.status_code == 200, first.text
        assert first.json()["active_design_version_id"] == v2.id
        assert stale.status_code == 409
        assert stale.json()["detail"] == "design_version_active_changed"
        detail = client.get(f"/api/v1/models/{model.id}", headers=auth_headers)
        assert detail.json()["active_design_version_id"] == v2.id

    def test_a_read_token_cannot_activate(
        self,
        client: TestClient,
        db_session: Session,
        model_with_v1,
        make_user,
        headers_for,
    ) -> None:
        model, v1 = model_with_v1
        v2 = build_design_version(db_session, model, parents=(v1,))
        reader = headers_for(make_user(superuser=True), scope="read")

        response = client.post(
            f"/api/v1/models/{model.id}/design-versions/{v2.id}/activate",
            json={"expected_active_version_id": v1.id},
            headers=reader,
        )

        assert response.status_code == 401

    def test_edits_the_description_without_touching_contents(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        model_with_v1,
    ) -> None:
        model, v1 = model_with_v1

        response = client.patch(
            f"/api/v1/models/{model.id}/design-versions/{v1.id}",
            json={"label": "  First print  ", "notes": "Works on the Mini"},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert (response.json()["label"], response.json()["notes"]) == (
            "First print",
            "Works on the Mini",
        )
        assert response.json()["file_count"] == 1

    def test_an_archived_version_reports_its_instants_in_utc(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        model_with_v1,
    ) -> None:
        model, v1 = model_with_v1
        v2 = build_design_version(db_session, model, parents=(v1,))

        response = client.patch(
            f"/api/v1/models/{model.id}/design-versions/{v2.id}",
            json={"archived": True},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        body = response.json()
        for instant in (body["created_at"], body["archived_at"]):
            assert datetime.fromisoformat(instant).utcoffset() == timedelta(0)


class TestRemoval:
    def test_a_mistaken_upload_can_be_taken_back(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        model_with_v1,
        make_model,
        tmp_path,
    ) -> None:
        use_local_storage(tmp_path)
        model, v1 = model_with_v1
        payload = content.binary_stl(triangles=12)
        digest = hashlib.sha256(payload).hexdigest()
        _upload(client, auth_headers, model, payload, parent_version_ids=[v1.id])
        mistaken = db_session.exec(select(File).where(File.sha256 == digest)).one()
        version_id, stored = mistaken.design_version_id, mistaken.path
        backend = get_backend()
        assert backend.exists(stored)

        removed = client.delete(
            f"/api/v1/models/{model.id}/design-versions/{version_id}",
            headers=auth_headers,
        )

        assert removed.status_code == 204, removed.text
        history = client.get(
            f"/api/v1/models/{model.id}/design-versions", headers=auth_headers
        ).json()
        assert [item["number"] for item in history["items"]] == [1]
        assert not backend.exists(stored)
        elsewhere = make_model("Where it belongs")
        home = build_design_version(db_session, elsewhere)
        accepted = client.post(
            f"/api/v1/models/{elsewhere.id}/design-versions/preflight",
            json={"sha256": digest, "parent_version_ids": [home.id]},
            headers=auth_headers,
        )
        assert accepted.json()["status"] == "available"

    def test_refuses_the_active_version(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        model_with_v1,
    ) -> None:
        model, v1 = model_with_v1

        refused = client.delete(
            f"/api/v1/models/{model.id}/design-versions/{v1.id}",
            headers=auth_headers,
        )

        assert refused.status_code == 409
        assert refused.json()["detail"] == "design_version_active_remove"

    def test_a_read_token_cannot_remove(
        self,
        client: TestClient,
        db_session: Session,
        model_with_v1,
        make_user,
        headers_for,
    ) -> None:
        model, v1 = model_with_v1
        v2 = build_design_version(db_session, model, parents=(v1,))
        reader = headers_for(make_user(superuser=True), scope="read")

        refused = client.delete(
            f"/api/v1/models/{model.id}/design-versions/{v2.id}",
            headers=reader,
        )

        assert refused.status_code == 401
        assert db_session.get(DesignVersion, v2.id) is not None


class TestHistoryVisibility:
    def test_a_model_the_caller_cannot_see_has_no_history(
        self,
        client: TestClient,
        db_session: Session,
        make_model,
        make_collection,
        user_headers,
    ) -> None:
        hidden = make_model("Hidden", collection=make_collection("Private"))
        build_design_version(db_session, hidden)

        response = client.get(
            f"/api/v1/models/{hidden.id}/design-versions", headers=user_headers()
        )

        assert response.status_code == 404


class TestPreflight:
    def test_classifies_a_file_without_disclosing_hidden_owners(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        model_with_v1,
        make_model,
        make_collection,
        make_user,
        headers_for,
        grant_role,
    ) -> None:
        model, v1 = model_with_v1
        own = db_session.exec(select(File).where(File.design_version_id == v1.id)).one()
        url = f"/api/v1/models/{model.id}/design-versions/preflight"

        available = client.post(
            url,
            json={"sha256": "f" * 64, "parent_version_ids": [v1.id]},
            headers=auth_headers,
        )
        duplicate = client.post(
            url,
            json={"sha256": model.hash, "parent_version_ids": [v1.id]},
            headers=auth_headers,
        )
        assert available.json()["status"] == "available"
        assert duplicate.json()["status"] == "duplicate"
        assert duplicate.json()["design_version_number"] == 1
        assert own.design_version_id == v1.id

        shelf = make_collection("Shelf")
        shared = make_model("Shared", collection=shelf)
        build_design_version(db_session, shared)
        private = make_model("Private", collection=make_collection("Private"))
        build_design_version(db_session, private)
        editor = make_user()
        grant_role(editor, shelf, CollectionRole.EDIT)
        headers = headers_for(editor)
        mine_url = f"/api/v1/models/{shared.id}/design-versions/preflight"
        shared_version = db_session.exec(
            select(DesignVersion).where(DesignVersion.model_id == shared.id)
        ).one()

        hidden = client.post(
            mine_url,
            json={"sha256": private.hash, "parent_version_ids": [shared_version.id]},
            headers=headers,
        )

        assert hidden.status_code == 200, hidden.text
        assert hidden.json() == {
            "status": "available",
            "design_version_id": None,
            "design_version_number": None,
            "model_id": None,
            "model_name": None,
        }

    @pytest.fixture
    def beside_a_private_twin(
        self,
        client,
        db_session,
        make_model,
        make_collection,
        make_user,
        headers_for,
        grant_role,
        tmp_path,
    ):
        """An editor's own Model, and geometry a Model they cannot see owns."""
        use_local_storage(tmp_path)
        payload = content.binary_stl(triangles=21)
        private = build_model(
            db_session,
            "Private",
            collection=make_collection("Private"),
            slug="private-twin",
            hash=hashlib.sha256(payload).hexdigest(),
        )
        build_design_version(db_session, private)
        shelf = make_collection("Shelf")
        mine = make_model("Mine", collection=shelf)
        v1 = build_design_version(db_session, mine)
        editor = make_user()
        grant_role(editor, shelf, CollectionRole.EDIT)
        return mine, v1, payload, headers_for(editor), private

    def test_a_private_twin_does_not_stop_a_new_version(
        self, client, db_session, beside_a_private_twin
    ) -> None:
        mine, v1, payload, headers, private = beside_a_private_twin

        _upload(client, headers, mine, payload, parent_version_ids=[v1.id])

        db_session.expire_all()
        added = db_session.exec(select(File).where(File.model_id == mine.id)).one()
        assert added.sha256 == hashlib.sha256(payload).hexdigest()
        assert db_session.get(DesignSourceHash, private.hash).model_id == private.id

    def test_the_second_copy_beside_a_private_twin_is_a_duplicate(
        self, client, beside_a_private_twin
    ) -> None:
        mine, v1, payload, headers, _private = beside_a_private_twin
        _upload(client, headers, mine, payload, parent_version_ids=[v1.id])

        again = client.post(
            f"/api/v1/models/{mine.id}/design-versions/preflight",
            json={
                "sha256": hashlib.sha256(payload).hexdigest(),
                "parent_version_ids": [v1.id],
            },
            headers=headers,
        )

        assert again.json()["status"] == "duplicate"


class TestSharePinning:
    def test_a_link_keeps_showing_its_version_after_another_is_activated(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        model_with_v1,
    ) -> None:
        model, v1 = model_with_v1
        v2 = build_design_version(db_session, model, parents=(v1,))
        newer = build_file(db_session, model, design_version=v2, filename="new.stl")
        created = client.post(
            f"/api/v1/models/{model.id}/shares",
            json={"expires_in_days": 7, "allow_download": False},
            headers=auth_headers,
        ).json()
        assert created["design_version_id"] == v1.id
        client.post(
            f"/api/v1/models/{model.id}/design-versions/{v2.id}/activate",
            json={"expected_active_version_id": v1.id},
            headers=auth_headers,
        )

        public = client.get(f"/api/v1/share/{created['token']}")
        reach = client.get(f"/api/v1/share/{created['token']}/files/{newer.id}/stl")

        assert public.status_code == 200, public.text
        assert [row["original_filename"] for row in public.json()["files"]] == [
            "bracket.stl"
        ]
        assert reach.status_code == 404

    def test_a_link_made_before_any_artifact_shows_the_first_version(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        make_model,
    ) -> None:
        model = make_model("Empty")
        created = client.post(
            f"/api/v1/models/{model.id}/shares",
            json={"expires_in_days": 7, "allow_download": False},
            headers=auth_headers,
        ).json()
        assert created["design_version_id"] is None

        from app.modules.library.design_versions import SourceDesign, place_artifact

        place_artifact(db_session, model.id, SourceDesign(model.hash), FileType.STL)
        db_session.commit()

        link = db_session.exec(
            select(ShareLink).where(ShareLink.model_id == model.id)
        ).one()
        db_session.refresh(model)
        assert link.design_version_id == model.active_design_version_id
