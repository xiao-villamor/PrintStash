"""Uploading bytes the library already holds.

An upload names a file, not a destination. When its bytes already belong to a
Model, that Model must stay exactly as it is until the person confirms it, a
Model in the Trash must stay there, and a Model the person may not edit must
not even be hinted at. A failure here renames, retags, resurrects or reveals
somebody's work.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    DesignVersion,
    File,
    FileType,
    Model,
    StagingLease,
)
from tests.factories import content
from tests.integration.api.v1._ingest_assertions import completed_job, drain_work

MESH = content.binary_stl(triangles=3)
MESH_SHA256 = hashlib.sha256(MESH).hexdigest()
OTHER_MESH = content.binary_stl(triangles=5)
ORCA_CONTEXT = json.dumps(
    {
        "version": 1,
        "classification": "single_object",
        "source": {
            "filename": "bracket.stl",
            "basename": "bracket",
            "first_object_name": "bracket.stl",
            "object_count": 1,
            "instance_count": 1,
            "plate_name": None,
            "project_name": None,
            "object_labels": [
                {"name": "bracket.stl", "object_id": "0", "copy_index": 0}
            ],
        },
        "slicer": {"name": "OrcaSlicer", "version": "2.3.2"},
        "printer": {"model": "Ender-3 V3 SE", "preset": "Ender profile"},
        "filaments": [{"type": "PLA", "preset": "Generic PLA"}],
        "process": {"preset": "Balanced Quality"},
        "print_stats": {"estimated_time_s": 4296},
        "field_sources": {"source.filename": "gcode_object_label"},
    }
)


@pytest.fixture(autouse=True)
def _storage(local_storage) -> None:
    del local_storage


@pytest.fixture
def upload(client):
    def send(headers, *, name="bracket.stl", data=MESH, **form):
        return client.post(
            "/api/v1/ingest/model",
            headers=headers,
            files={"file": (name, data, "model/stl")},
            data=form,
        )

    return send


@pytest.fixture
def outcome(client):
    """The Job an upload left behind, whatever its result."""

    def read(response) -> dict:
        assert response.status_code == 202, response.text
        drain_work()
        return client.get(
            f"/api/v1/jobs/{response.json()['job_id']}",
            headers={"Authorization": response.request.headers["authorization"]},
        ).json()

    return read


@pytest.fixture
def slice_of_mesh(client):
    """Send G-code that names MESH as the file it was sliced from."""

    def send(headers, **form):
        return client.post(
            "/api/v1/ingest/orca",
            headers=headers,
            files={"file": ("bracket.gcode", b"G28\nG1 X1 Y1\n", "text/plain")},
            data={"source_hash": MESH_SHA256, "collection": "mine", **form},
        )

    return send


@pytest.fixture
def known(client, upload, auth_headers) -> dict:
    """A Model that already owns MESH."""
    return completed_job(
        client, upload(auth_headers, model_name="Original", tags="printed")
    )


@pytest.fixture
def detail(client, auth_headers):
    def read(model_id: int) -> dict:
        response = client.get(f"/api/v1/models/{model_id}", headers=auth_headers)
        assert response.status_code == 200, response.text
        return response.json()

    return read


def _files_of(session: Session, model_id: int) -> list[File]:
    session.expire_all()
    return list(session.exec(select(File).where(File.model_id == model_id)).all())


class TestUploadWithoutConfirmation:
    def test_reuse_releases_only_the_temporary_upload(
        self, client, db_session, auth_headers, upload, known
    ) -> None:
        response = upload(auth_headers, name="alias.stl")
        job_id = response.json()["job_id"]
        lease = db_session.exec(
            select(StagingLease).where(StagingLease.job_id == job_id)
        ).one()
        path, receipt = Path(lease.path), lease.id
        assert path.read_bytes() == MESH

        again = completed_job(client, response)

        assert again["file_id"] == known["file_id"]
        db_session.expire_all()
        assert db_session.get(StagingLease, receipt) is None
        assert not path.exists()
        original = client.get(
            f"/api/v1/files/{known['file_id']}/download", headers=auth_headers
        )
        assert original.content == MESH

    def test_known_bytes_leave_the_existing_model_as_it_was(
        self, client, db_session, auth_headers, upload, known, detail
    ) -> None:
        before = detail(known["model_id"])

        again = completed_job(
            client,
            upload(auth_headers, name="alias.stl", model_name="Alias", tags="new-tag"),
        )

        after = detail(known["model_id"])
        assert again["model_id"] == known["model_id"]
        assert again["file_id"] == known["file_id"]
        assert again["result"]["deduplicated"] is True
        assert again["result"]["created"] is False
        assert (after["name"], after["tags"]) == ("Original", before["tags"])
        assert len(_files_of(db_session, known["model_id"])) == 1

    def test_known_bytes_do_not_move_a_model_at_the_root(
        self, client, auth_headers, upload, known, detail, make_collection
    ) -> None:
        shelf = make_collection("Shelf")

        completed_job(client, upload(auth_headers, collection=shelf.path))

        assert detail(known["model_id"])["collection"] is None

    def test_a_trashed_model_stays_in_the_trash(
        self, client, db_session, auth_headers, upload, known, outcome
    ) -> None:
        client.delete(f"/api/v1/models/{known['model_id']}", headers=auth_headers)

        job = outcome(upload(auth_headers, name="again.stl"))

        assert job["state"] == "failed"
        assert job["error"] == "upload_in_trash"
        db_session.expire_all()
        model = db_session.get(Model, known["model_id"])
        assert model is not None and model.deleted_at is not None
        assert len(_files_of(db_session, known["model_id"])) == 1

    def test_a_trashed_file_stays_in_the_trash(
        self, client, db_session, auth_headers, upload, known, outcome
    ) -> None:
        client.delete(
            f"/api/v1/models/{known['model_id']}/files/{known['file_id']}",
            headers=auth_headers,
        )

        job = outcome(upload(auth_headers))

        assert job["error"] == "upload_in_trash"
        [kept] = _files_of(db_session, known["model_id"])
        assert kept.deleted_at is not None

    def test_different_bytes_with_the_same_name_make_another_model(
        self, client, auth_headers, upload, known
    ) -> None:
        other = completed_job(
            client, upload(auth_headers, data=OTHER_MESH, model_name="Original")
        )

        assert other["model_id"] != known["model_id"]
        assert other["result"]["created"] is True

    def test_a_model_whose_own_file_is_gone_is_not_joined(
        self, client, db_session, auth_headers, upload, make_model, make_file
    ) -> None:
        holder = make_model("Kept notes", hash=MESH_SHA256)
        make_file(holder, file_type=FileType.GCODE, filename="old.gcode")

        fresh = completed_job(client, upload(auth_headers))

        assert fresh["model_id"] != holder.id
        assert len(_files_of(db_session, holder.id)) == 1


class TestUploadBesideAnotherUsersModel:
    """Someone else's identical file changes nothing and is never mentioned."""

    @pytest.fixture
    def editor(self, make_user, make_collection, grant_role, headers_for) -> dict:
        user = make_user("editor")
        grant_role(user, make_collection("Mine"), CollectionRole.EDIT)
        return headers_for(user)

    @pytest.mark.parametrize("trashed", [False, True], ids=["live", "trashed"])
    def test_a_private_match_yields_an_own_model(
        self,
        client,
        db_session,
        upload,
        editor,
        make_collection,
        make_model,
        make_file,
        trashed,
    ) -> None:
        hidden = make_model(
            "Secret", collection=make_collection("Private"), hash=MESH_SHA256
        )
        make_file(hidden, file_type=FileType.STL, sha256=MESH_SHA256)
        hidden.deleted_at = utcnow() if trashed else None
        db_session.add(hidden)
        db_session.commit()

        own = completed_job(client, upload(editor, collection="mine"))

        assert own["model_id"] != hidden.id
        assert own["result"]["created"] is True
        assert "deduplicated" not in own["result"]
        assert len(_files_of(db_session, hidden.id)) == 1

    def test_the_own_copy_is_recognised_next_time(
        self, client, upload, editor, make_collection, make_model, make_file
    ) -> None:
        hidden = make_model(
            "Secret", collection=make_collection("Private"), hash=MESH_SHA256
        )
        make_file(hidden, file_type=FileType.STL, sha256=MESH_SHA256)
        own = completed_job(client, upload(editor, collection="mine"))

        again = completed_job(client, upload(editor, collection="mine"))

        assert again["model_id"] == own["model_id"]
        assert again["file_id"] == own["file_id"]

    @pytest.fixture
    def own_copy(
        self, client, upload, editor, make_collection, make_model, make_file
    ) -> dict:
        """The editor's own copy of a piece whose first Model is private."""
        hidden = make_model(
            "Secret", collection=make_collection("Private"), hash=MESH_SHA256
        )
        make_file(hidden, file_type=FileType.STL, sha256=MESH_SHA256)
        return completed_job(client, upload(editor, collection="mine"))

    def test_sliced_gcode_joins_the_own_copy(
        self, client, db_session, editor, own_copy, slice_of_mesh
    ) -> None:
        sliced = completed_job(client, slice_of_mesh(editor))

        assert sliced["model_id"] == own_copy["model_id"]
        versions = {
            file.design_version_id
            for file in _files_of(db_session, own_copy["model_id"])
        }
        assert len(versions) == 1

    def test_orca_gcode_joins_the_own_copy(
        self, client, editor, own_copy, slice_of_mesh
    ) -> None:
        sliced = completed_job(
            client, slice_of_mesh(editor, native_context=ORCA_CONTEXT)
        )

        assert sliced["model_id"] == own_copy["model_id"]

    def test_orca_gcode_of_a_private_file_answers_as_for_unknown_bytes(
        self,
        client,
        editor,
        make_collection,
        make_model,
        make_file,
        slice_of_mesh,
    ) -> None:
        hidden = make_model(
            "Secret", collection=make_collection("Private"), hash=MESH_SHA256
        )
        make_file(hidden, file_type=FileType.STL, sha256=MESH_SHA256)
        completed_job(
            client,
            client.post(
                "/api/v1/ingest/model",
                headers=editor,
                files={"file": ("bracket.stl", OTHER_MESH, "model/stl")},
                data={"collection": "mine"},
            ),
        )

        private = slice_of_mesh(editor, native_context=ORCA_CONTEXT)
        unknown = slice_of_mesh(
            editor, native_context=ORCA_CONTEXT, source_hash="a" * 64
        )

        assert (private.status_code, private.json()["detail"]) == (
            422,
            "orca_source_identity_conflict",
        )
        assert private.json() == unknown.json()

    def test_sliced_gcode_leaves_a_trashed_own_copy_in_the_trash(
        self, client, db_session, editor, own_copy, slice_of_mesh
    ) -> None:
        client.delete(f"/api/v1/models/{own_copy['model_id']}", headers=editor)

        sliced = completed_job(client, slice_of_mesh(editor))

        assert sliced["model_id"] != own_copy["model_id"]
        assert len(_files_of(db_session, own_copy["model_id"])) == 1


class TestConfirmedUpload:
    def test_a_confirmed_model_receives_the_tags(
        self, client, db_session, auth_headers, upload, known, detail
    ) -> None:
        again = completed_job(
            client,
            upload(
                auth_headers,
                name="alias.stl",
                tags="new-tag",
                existing_model_id=str(known["model_id"]),
            ),
        )

        assert again["model_id"] == known["model_id"]
        assert set(detail(known["model_id"])["tags"]) == {"printed", "new-tag"}
        assert len(_files_of(db_session, known["model_id"])) == 1

    def test_a_confirmed_restore_brings_back_the_model(
        self, client, db_session, auth_headers, upload, known, detail
    ) -> None:
        client.delete(f"/api/v1/models/{known['model_id']}", headers=auth_headers)

        again = completed_job(
            client,
            upload(
                auth_headers,
                existing_model_id=str(known["model_id"]),
                restore_existing="true",
            ),
        )

        assert again["file_id"] == known["file_id"]
        assert detail(known["model_id"])["name"] == "Original"
        assert len(_files_of(db_session, known["model_id"])) == 1

    def test_a_confirmed_restore_brings_back_the_file(
        self, client, auth_headers, upload, known, detail
    ) -> None:
        client.delete(
            f"/api/v1/models/{known['model_id']}/files/{known['file_id']}",
            headers=auth_headers,
        )

        completed_job(
            client,
            upload(
                auth_headers,
                existing_model_id=str(known["model_id"]),
                restore_existing="true",
            ),
        )

        files = detail(known["model_id"])["files"]
        assert [row["id"] for row in files] == [known["file_id"]]

    def test_a_model_trashed_after_the_confirmation_is_not_restored(
        self, client, db_session, auth_headers, upload, known, outcome
    ) -> None:
        client.delete(f"/api/v1/models/{known['model_id']}", headers=auth_headers)

        job = outcome(upload(auth_headers, existing_model_id=str(known["model_id"])))

        assert job["error"] == "upload_in_trash"
        db_session.expire_all()
        assert db_session.get(Model, known["model_id"]).deleted_at is not None

    def test_a_model_without_these_bytes_cannot_be_confirmed(
        self, db_session, auth_headers, upload, make_model, outcome
    ) -> None:
        unrelated = make_model("Unrelated")

        job = outcome(upload(auth_headers, existing_model_id=str(unrelated.id)))

        assert job["error"] == "upload_destination_changed"
        assert _files_of(db_session, unrelated.id) == []

    def test_a_viewer_cannot_confirm_a_model(
        self,
        db_session,
        upload,
        make_user,
        headers_for,
        make_collection,
        grant_role,
        make_model,
        make_file,
        outcome,
    ) -> None:
        shared = make_collection("Shared")
        viewer = make_user("viewer")
        grant_role(viewer, shared, CollectionRole.VIEW)
        grant_role(viewer, make_collection("Mine"), CollectionRole.EDIT)
        model = make_model("Shared part", collection=shared, hash=MESH_SHA256)
        make_file(model, file_type=FileType.STL, sha256=MESH_SHA256)

        job = outcome(
            upload(
                headers_for(viewer),
                collection="mine",
                tags="intruder",
                existing_model_id=str(model.id),
            )
        )

        assert job["error"] == "upload_destination_changed"
        db_session.refresh(model)
        assert model.tags == []


class TestKnownFiles:
    """POST /ingest/known-files: what the dialog asks before it uploads."""

    @pytest.fixture
    def ask(self, client):
        def send(headers, *digests: str):
            return client.post(
                "/api/v1/ingest/known-files",
                headers=headers,
                json={"sha256": list(digests)},
            )

        return send

    def test_names_the_model_that_holds_the_file(
        self, ask, auth_headers, make_collection, make_model, make_file
    ) -> None:
        shelf = make_collection("Brackets", parent=make_collection("Functional"))
        model = make_model("Corner", collection=shelf, hash=MESH_SHA256)
        make_file(
            model, file_type=FileType.STL, filename="corner.stl", sha256=MESH_SHA256
        )

        response = ask(auth_headers, MESH_SHA256, "0" * 64)

        assert response.status_code == 200, response.text
        assert response.json() == {
            "matches": [
                {
                    "sha256": MESH_SHA256,
                    "state": "live",
                    "model_id": model.id,
                    "model_name": "Corner",
                    "collection_label": "Functional/Brackets",
                    "original_filename": "corner.stl",
                }
            ]
        }

    def test_says_the_model_is_in_the_trash(
        self, client, ask, auth_headers, known
    ) -> None:
        client.delete(f"/api/v1/models/{known['model_id']}", headers=auth_headers)

        [match] = ask(auth_headers, MESH_SHA256).json()["matches"]

        assert (match["state"], match["model_name"]) == ("model_trashed", "Original")

    def test_says_the_file_is_in_the_trash(
        self, client, ask, auth_headers, known
    ) -> None:
        client.delete(
            f"/api/v1/models/{known['model_id']}/files/{known['file_id']}",
            headers=auth_headers,
        )

        [match] = ask(auth_headers, MESH_SHA256).json()["matches"]

        assert match["state"] == "file_trashed"

    def test_a_live_copy_wins_over_one_in_the_trash(
        self, ask, auth_headers, make_model, make_file
    ) -> None:
        gone = make_model("Gone", trashed=True, hash=MESH_SHA256)
        make_file(gone, file_type=FileType.STL, sha256=MESH_SHA256)
        kept = make_model("Kept")
        make_file(kept, file_type=FileType.STL, sha256=MESH_SHA256)

        [match] = ask(auth_headers, MESH_SHA256).json()["matches"]

        assert match["model_id"] == kept.id

    @pytest.mark.parametrize("role", [None, CollectionRole.VIEW])
    def test_never_mentions_a_model_the_caller_may_not_edit(
        self,
        ask,
        make_user,
        headers_for,
        make_collection,
        grant_role,
        make_model,
        make_file,
        role,
    ) -> None:
        shelf = make_collection("Private")
        stranger = make_user("stranger")
        grant_role(
            stranger,
            shelf if role else make_collection("Mine"),
            role or CollectionRole.EDIT,
        )
        model = make_model("Secret", collection=shelf, hash=MESH_SHA256)
        make_file(model, file_type=FileType.STL, sha256=MESH_SHA256)

        response = ask(headers_for(stranger), MESH_SHA256)

        assert response.json() == {"matches": []}

    def test_refuses_a_value_that_is_not_a_digest(self, ask, auth_headers) -> None:
        assert ask(auth_headers, "bracket.stl").status_code == 422

    def test_requires_a_writer(self, ask, user_headers) -> None:
        response = ask(user_headers("reader", scope="read"), MESH_SHA256)

        assert response.status_code == 401


class TestResumableUploadOfKnownBytes:
    @pytest.fixture
    def send(self, client, auth_headers):
        def run(**options) -> dict:
            created = client.post(
                "/api/v1/artifact-uploads",
                headers=auth_headers,
                json={
                    "purpose": "model",
                    "target_role": "new_model",
                    "filename": "again.stl",
                    "media_type": "model/stl",
                    "size_bytes": len(MESH),
                    "sha256": MESH_SHA256,
                    **options,
                },
            )
            assert created.status_code == 201, created.text
            upload_id = created.json()["id"]
            client.put(
                f"/api/v1/artifact-uploads/{upload_id}/chunks/0",
                params={"offset": 0, "length": len(MESH), "sha256": MESH_SHA256},
                content=MESH,
                headers=auth_headers,
            )
            finalized = client.post(
                f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=auth_headers
            )
            assert finalized.status_code == 200, finalized.text
            drain_work()
            return client.get(
                f"/api/v1/jobs/{finalized.json()['job_id']}", headers=auth_headers
            ).json()

        return run

    def test_leaves_the_existing_model_as_it_was(
        self, db_session, send, known, detail
    ) -> None:
        job = send(tags="new-tag")

        assert job["file_id"] == known["file_id"]
        assert detail(known["model_id"])["tags"] == ["printed"]
        assert len(_files_of(db_session, known["model_id"])) == 1

    def test_applies_a_confirmed_destination(self, send, known, detail) -> None:
        send(tags="new-tag", existing_model_id=known["model_id"])

        assert set(detail(known["model_id"])["tags"]) == {"printed", "new-tag"}

    def test_the_same_file_as_a_new_version_adds_nothing(
        self, client, db_session, auth_headers, known
    ) -> None:
        [parent] = db_session.exec(
            select(DesignVersion.id).where(DesignVersion.model_id == known["model_id"])
        ).all()
        response = client.post(
            "/api/v1/artifact-uploads",
            headers=auth_headers,
            json={
                "purpose": "design_version",
                "target_role": "model_design_version",
                "target_id": str(known["model_id"]),
                "filename": "renamed.stl",
                "size_bytes": len(MESH),
                "sha256": MESH_SHA256,
                "parent_version_ids": [parent],
            },
        )

        assert response.status_code == 409
        assert response.json()["detail"] == "design_version_duplicate"
        assert len(_files_of(db_session, known["model_id"])) == 1
