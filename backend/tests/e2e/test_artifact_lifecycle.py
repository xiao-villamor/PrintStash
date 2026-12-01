"""Published mesh files survive Trash and release their owned bytes on purge."""

from pathlib import Path

import pytest
from sqlmodel import select

from app.db.models import ArtifactDerivative, DerivativeKind, File, Model
from tests.e2e._jobs import completed_job
from tests.factories import content


async def _ingest_mesh(api, headers, name, payload):
    response = await api.post(
        "/api/v1/ingest/model",
        headers=headers,
        files={"file": (f"{name}.stl", payload, "model/stl")},
        data={"model_name": name},
    )
    return await completed_job(api, response, headers)


@pytest.mark.critical
@pytest.mark.asyncio
class TestArtifactLifecycle:
    async def test_restore_serves_the_original_uploaded_mesh(
        self, api, superuser_headers, e2e_db
    ):
        mesh = content.binary_stl()
        job = await _ingest_mesh(api, superuser_headers, "restorable", mesh)
        artifact = e2e_db.get(File, job["file_id"])
        assert artifact is not None
        blob = Path(artifact.path)
        model_url = f"/api/v1/models/{job['model_id']}"
        download_url = f"/api/v1/files/{job['file_id']}/download"
        trashed = await api.delete(model_url, headers=superuser_headers)
        assert trashed.status_code == 204, trashed.text
        hidden = await api.get(download_url, headers=superuser_headers)
        assert hidden.status_code == 404, hidden.text
        assert blob.read_bytes() == mesh

        restored = await api.post(f"{model_url}/restore", headers=superuser_headers)

        assert restored.status_code == 200, restored.text
        available = await api.get(download_url, headers=superuser_headers)
        assert available.status_code == 200, available.text
        assert available.content == mesh

    async def test_purge_removes_the_uploaded_mesh_with_its_generated_cover(
        self, api, superuser_headers, e2e_db
    ):
        mesh = content.binary_stl()
        other_mesh = content.binary_stl(triangles=4)
        job = await _ingest_mesh(api, superuser_headers, "purge-me", mesh)
        other_job = await _ingest_mesh(api, superuser_headers, "keep-me", other_mesh)
        artifact = e2e_db.get(File, job["file_id"])
        other_artifact = e2e_db.get(File, other_job["file_id"])
        assert artifact is not None and artifact.thumbnail_path is not None
        assert other_artifact is not None and other_artifact.thumbnail_path is not None
        blob = Path(artifact.path)
        cover = Path(artifact.thumbnail_path)
        other_blob = Path(other_artifact.path)
        other_cover = Path(other_artifact.thumbnail_path)
        assert blob.read_bytes() == mesh
        assert other_blob.read_bytes() == other_mesh
        assert cover.stat().st_size > 0
        other_cover_bytes = other_cover.read_bytes()
        assert other_cover_bytes
        model_url = f"/api/v1/models/{job['model_id']}"
        trashed = await api.delete(model_url, headers=superuser_headers)
        assert trashed.status_code == 204, trashed.text

        purged = await api.delete(f"{model_url}/purge", headers=superuser_headers)

        assert purged.status_code == 200, purged.text
        assert purged.json()["purged_model_ids"] == [job["model_id"]]
        assert purged.json()["storage_pending"] == 0
        assert purged.json()["storage_blocked"] == 0
        assert not blob.exists(), blob
        assert not cover.exists(), cover
        assert other_blob.read_bytes() == other_mesh
        assert other_cover.read_bytes() == other_cover_bytes
        e2e_db.expire_all()
        assert e2e_db.get(Model, job["model_id"]) is None
        assert e2e_db.get(File, job["file_id"]) is None

    async def test_purge_reclaims_the_published_multi_angle_bundle(
        self, api, superuser_headers, e2e_db
    ):
        enabled = await api.put(
            "/api/v1/config",
            headers=superuser_headers,
            json={"derivatives_previews_enabled": True},
        )
        assert enabled.status_code == 200, enabled.text
        job = await _ingest_mesh(
            api, superuser_headers, "multi-angle", content.binary_stl()
        )
        derivative = e2e_db.exec(
            select(ArtifactDerivative).where(
                ArtifactDerivative.file_id == job["file_id"],
                ArtifactDerivative.kind == DerivativeKind.PREVIEWS,
            )
        ).one()
        assert derivative.storage_key is not None
        derivative_id = derivative.id
        bundle = Path(derivative.storage_key)
        assert bundle.stat().st_size > 0
        model_url = f"/api/v1/models/{job['model_id']}"
        model = await api.get(model_url, headers=superuser_headers)
        assert model.status_code == 200, model.text
        views = model.json()["previews"]["published"]["views"]
        assert len(views) > 1
        image = await api.get(views[0]["url"], headers=superuser_headers)
        assert image.status_code == 200, image.text
        trashed = await api.delete(model_url, headers=superuser_headers)
        assert trashed.status_code == 204, trashed.text

        purged = await api.delete(f"{model_url}/purge", headers=superuser_headers)

        assert purged.status_code == 200, purged.text
        assert purged.json()["storage_pending"] == 0
        assert purged.json()["storage_blocked"] == 0
        assert not bundle.exists(), bundle
        e2e_db.expire_all()
        assert e2e_db.get(ArtifactDerivative, derivative_id) is None
