"""Persist an editable project without losing its original source."""

import pytest

from tests._env import use_local_storage
from tests.fixtures.three_mf_projects import build_profile_project
from tests.integration.api.v1._ingest_assertions import completed_job


def test_saves_editable_project_under_the_source(tmp_path, client, auth_headers):
    use_local_storage(tmp_path)
    original = build_profile_project({"printer_model": "P1S", "layer_height": "0.2"})
    edited = build_profile_project({"printer_model": "QIDI Q2", "layer_height": "0.16"})
    source = completed_job(
        client,
        client.post(
            "/api/v1/ingest/model",
            headers=auth_headers,
            files={"file": ("source.3mf", original, "model/3mf")},
        ),
    )
    versions_url = f"/api/v1/files/{source['file_id']}/project-versions"
    saved = completed_job(
        client,
        client.post(
            versions_url,
            headers=auth_headers,
            files={"file": ("project.3mf", edited, "model/3mf")},
            data={"operation_id": "49687542-4deb-4b83-bbff-a808cb5c2401"},
        ),
    )
    assert saved["model_id"] == source["model_id"]
    assert saved["file_id"] != source["file_id"]
    history = client.get(versions_url, headers=auth_headers)
    assert history.status_code == 200, history.text
    assert history.json()["latest_file_id"] == saved["file_id"]
    detail = client.get(f"/api/v1/models/{source['model_id']}", headers=auth_headers)
    assert detail.status_code == 200, detail.text
    files = {file["id"]: file for file in detail.json()["files"]}
    assert "project_source_id" not in files[source["file_id"]]
    assert files[saved["file_id"]]["project_source_id"] == source["file_id"]
    for file_id, expected in (
        (source["file_id"], original),
        (saved["file_id"], edited),
    ):
        download = client.get(f"/api/v1/files/{file_id}/download", headers=auth_headers)
        assert download.status_code == 200, download.text
        assert download.content == expected


def test_stale_retry_cannot_restore_an_older_project(tmp_path, client, auth_headers):
    use_local_storage(tmp_path)
    original = build_profile_project({"printer_model": "P1S", "layer_height": "0.2"})
    source = completed_job(
        client,
        client.post(
            "/api/v1/ingest/model",
            headers=auth_headers,
            files={"file": ("source.3mf", original, "model/3mf")},
        ),
    )
    versions_url = f"/api/v1/files/{source['file_id']}/project-versions"

    def save(operation_id, project):
        return completed_job(
            client,
            client.post(
                versions_url,
                headers=auth_headers,
                files={"file": ("project.3mf", project, "model/3mf")},
                data={"operation_id": operation_id},
            ),
        )["file_id"]

    first_operation = "49687542-4deb-4b83-bbff-a808cb5c2401"
    first_project = build_profile_project(
        {"printer_model": "QIDI Q2", "layer_height": "0.16"}
    )
    second_project = build_profile_project(
        {"printer_model": "QIDI Q2", "layer_height": "0.24"}
    )
    first = save(first_operation, first_project)
    second = save("6e6d06a1-d905-43c7-b9eb-5babd05692b5", second_project)
    assert save(first_operation, first_project) == first
    history = client.get(versions_url, headers=auth_headers)
    assert history.status_code == 200, history.text
    assert history.json()["latest_file_id"] == second


def test_rejects_reused_operation_with_different_bytes(tmp_path, client, auth_headers):
    from tests.integration.api.v1._ingest_assertions import drain_work

    use_local_storage(tmp_path)
    original = build_profile_project({"printer_model": "P1S", "layer_height": "0.2"})
    source = completed_job(
        client,
        client.post(
            "/api/v1/ingest/model",
            headers=auth_headers,
            files={"file": ("source.3mf", original, "model/3mf")},
        ),
    )
    versions_url = f"/api/v1/files/{source['file_id']}/project-versions"

    def submit(layer_height):
        project = build_profile_project(
            {"printer_model": "QIDI Q2", "layer_height": layer_height}
        )
        return client.post(
            versions_url,
            headers=auth_headers,
            files={"file": ("project.3mf", project, "model/3mf")},
            data={"operation_id": "49687542-4deb-4b83-bbff-a808cb5c2401"},
        )

    first = completed_job(client, submit("0.16"))
    retry = submit("0.24")
    assert retry.status_code == 202, retry.text
    drain_work()
    job_id = retry.json()["job_id"]
    rejected = client.get(f"/api/v1/jobs/{job_id}", headers=auth_headers).json()
    assert rejected["state"] == "failed", rejected
    assert rejected["error"] == "project_save_operation_conflict"
    history = client.get(versions_url, headers=auth_headers)
    assert history.json()["file_ids"] == [first["file_id"]]


@pytest.mark.parametrize("external", [False, True], ids=["vault", "external"])
def test_project_upload_requires_edit_access(
    tmp_path, client, auth_headers, make_collection, user_headers, db_session, external
):
    use_local_storage(tmp_path)
    collection = make_collection("Private projects")
    project = build_profile_project({"printer_model": "P1S", "layer_height": "0.2"})
    source = completed_job(
        client,
        client.post(
            "/api/v1/ingest/model",
            headers=auth_headers,
            files={"file": ("source.3mf", project, "model/3mf")},
            data={"collection": collection.path},
        ),
    )
    from app.db.models import File

    artifact = db_session.get(File, source["file_id"])
    artifact.is_external = external
    db_session.add(artifact)
    db_session.commit()
    versions_url = f"/api/v1/files/{source['file_id']}/project-versions"
    denied = client.post(
        versions_url,
        headers=user_headers("outside-project-editor", scope="write"),
        files={"file": ("project.3mf", project, "model/3mf")},
        data={"operation_id": "49687542-4deb-4b83-bbff-a808cb5c2401"},
    )
    assert denied.status_code == 403, denied.text
    history = client.get(versions_url, headers=auth_headers)
    assert history.json() == {"latest_file_id": None, "file_ids": []}


@pytest.mark.parametrize("external", [False, True], ids=["vault", "external"])
def test_queued_project_save_rechecks_source_permission(
    external,
    tmp_path,
    client,
    auth_headers,
    db_session,
    make_collection,
    make_user,
    grant_role,
    headers_for,
):
    from app.db.models import CollectionRole
    from tests.integration.api.v1._ingest_assertions import drain_work

    use_local_storage(tmp_path)
    collection = make_collection("Shared projects")
    editor = make_user("temporary-editor")
    grant = grant_role(editor, collection, CollectionRole.EDIT)
    editor_headers = headers_for(editor, scope="write")
    original = build_profile_project({"printer_model": "P1S", "layer_height": "0.2"})
    edited = build_profile_project({"printer_model": "QIDI Q2", "layer_height": "0.15"})
    source = completed_job(
        client,
        client.post(
            "/api/v1/ingest/model",
            headers=auth_headers,
            files={"file": ("source.3mf", original, "model/3mf")},
            data={"collection": collection.path},
        ),
    )
    from app.db.models import File

    artifact = db_session.get(File, source["file_id"])
    artifact.is_external = external
    db_session.add(artifact)
    db_session.commit()
    versions_url = f"/api/v1/files/{source['file_id']}/project-versions"
    accepted = client.post(
        versions_url,
        headers=editor_headers,
        files={"file": ("edited.3mf", edited, "model/3mf")},
        data={"operation_id": "49687542-4deb-4b83-bbff-a808cb5c2401"},
    )
    assert accepted.status_code == 202, accepted.text
    db_session.delete(grant)
    db_session.commit()

    drain_work()

    job_id = accepted.json()["job_id"]
    job = client.get(f"/api/v1/jobs/{job_id}", headers=editor_headers).json()
    assert job["state"] == "failed", job
    assert job["error"] == "collection_permission_denied", job
    assert client.get(versions_url, headers=auth_headers).json()["file_ids"] == []


def test_project_upload_targets_the_named_source_id_even_with_matching_bytes(
    tmp_path, client, auth_headers
):
    use_local_storage(tmp_path)

    def ingest(height):
        raw = build_profile_project({"printer_model": "P1S", "layer_height": height})
        receipt = completed_job(
            client,
            client.post(
                "/api/v1/ingest/model",
                headers=auth_headers,
                files={"file": ("same-name.3mf", raw, "model/3mf")},
            ),
        )
        return raw, receipt

    _, first = ingest("0.2")
    second_bytes, second = ingest("0.16")
    assert first["model_id"] != second["model_id"]
    first_url = f"/api/v1/files/{first['file_id']}/project-versions"
    saved = completed_job(
        client,
        client.post(
            first_url,
            headers=auth_headers,
            files={"file": ("same-name.3mf", second_bytes, "model/3mf")},
            data={"operation_id": "49687542-4deb-4b83-bbff-a808cb5c2401"},
        ),
    )
    assert saved["model_id"] == first["model_id"]
    assert client.get(first_url, headers=auth_headers).json()["file_ids"] == [
        saved["file_id"]
    ]
    second_url = f"/api/v1/files/{second['file_id']}/project-versions"
    assert client.get(second_url, headers=auth_headers).json()["file_ids"] == []


@pytest.fixture
def external_project_source(tmp_path, make_model, make_file, make_external_library):
    from hashlib import sha256

    use_local_storage(tmp_path)
    original = build_profile_project({"printer_model": "P1S", "layer_height": "0.2"})
    root = tmp_path / "read-only-nas"
    root.mkdir()
    path = root / "source.3mf"
    path.write_bytes(original)
    library = make_external_library(root, root_identity=None)
    source = make_file(
        make_model("external-project"),
        filename=path.name,
        ftype="3mf",
        path=str(path),
        size_bytes=len(original),
        sha256=sha256(original).hexdigest(),
        is_external=True,
        external_library_id=library.id,
        source_key=path.name,
    )
    path.chmod(0o444)
    root.chmod(0o555)
    yield source, path, original
    root.chmod(0o755)
    path.chmod(0o644)


def test_opens_external_source(client, auth_headers, external_project_source):
    source, _, original = external_project_source
    versions = client.get(
        f"/api/v1/files/{source.id}/project-versions", headers=auth_headers
    )
    assert versions.status_code == 200, versions.text
    assert versions.json() == {"latest_file_id": None, "file_ids": []}
    download = client.get(f"/api/v1/files/{source.id}/download", headers=auth_headers)
    assert download.status_code == 200, download.text
    assert download.content == original


def test_saves_external_project_in_vault(client, auth_headers, external_project_source):
    source, path, original = external_project_source
    edited = build_profile_project({"printer_model": "QIDI Q2", "layer_height": "0.16"})
    url = f"/api/v1/files/{source.id}/project-versions"
    saved = completed_job(
        client,
        client.post(
            url,
            headers=auth_headers,
            files={"file": ("project.3mf", edited, "model/3mf")},
            data={"operation_id": "49687542-4deb-4b83-bbff-a808cb5c2401"},
        ),
    )
    assert saved["model_id"] == source.model_id
    detail = client.get(
        f"/api/v1/models/{source.model_id}", headers=auth_headers
    ).json()
    files = {file["id"]: file for file in detail["files"]}
    assert files[saved["file_id"]]["is_external"] is False
    assert files[saved["file_id"]]["project_source_id"] == source.id
    assert (
        client.get(url, headers=auth_headers).json()["latest_file_id"]
        == saved["file_id"]
    )
    assert (
        client.get(
            f"/api/v1/files/{saved['file_id']}/download", headers=auth_headers
        ).content
        == edited
    )
    assert path.read_bytes() == original
    assert list(path.parent.iterdir()) == [path]


def test_external_save_retry_is_idempotent(
    client, auth_headers, external_project_source
):
    source, _, original = external_project_source
    url = f"/api/v1/files/{source.id}/project-versions"

    def save():
        return completed_job(
            client,
            client.post(
                url,
                headers=auth_headers,
                files={"file": ("project.3mf", original, "model/3mf")},
                data={"operation_id": "49687542-4deb-4b83-bbff-a808cb5c2401"},
            ),
        )

    first = save()
    assert save()["file_id"] == first["file_id"]
    assert first["file_id"] != source.id
    assert client.get(url, headers=auth_headers).json()["file_ids"] == [
        first["file_id"]
    ]


def test_external_project_save_rejects_read_scope(
    client, external_project_source, user_headers
):
    source, _, original = external_project_source
    denied = client.post(
        f"/api/v1/files/{source.id}/project-versions",
        headers=user_headers("read-project", scope="read"),
        files={"file": ("project.3mf", original, "model/3mf")},
        data={"operation_id": "49687542-4deb-4b83-bbff-a808cb5c2401"},
    )
    assert denied.status_code == 401, denied.text
    assert denied.json()["detail"] == "insufficient_scope"


@pytest.mark.parametrize("ftype", ["stl", "gcode"], ids=["mesh", "sliced"])
def test_rejects_non_project_source(client, auth_headers, make_model, make_file, ftype):
    source = make_file(make_model("not-a-project"), ftype=ftype, is_external=True)
    response = client.get(
        f"/api/v1/files/{source.id}/project-versions", headers=auth_headers
    )
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "project_source_not_found"
