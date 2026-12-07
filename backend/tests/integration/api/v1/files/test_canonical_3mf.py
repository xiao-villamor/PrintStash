"""Downloading an STL or 3MF Artifact as a compact, canonical 3MF.

The package is an on-demand derivative: the first request records demand and
answers 202, a Job converts in a supervised worker through the native writer,
and later requests serve the package or retain the reason it was refused. The
original Artifact is never changed.
"""

from __future__ import annotations

import hashlib
import io
import zipfile

import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient
from sqlmodel import select

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import DerivativeKind, DerivativeState, Job, JobKind
from app.modules.derivatives import records
from app.modules.derivatives.kinds import group
from app.modules.derivatives.source import DerivativeSource
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories.three_mf_pilot import load_case
from tests.fixtures.three_mf_projects import build_3d_builder_component_project
from tests.integration.api.v1._ingest_assertions import drain_work
from tests.paths import TESTDATA_DIR

CUBE_STL = (TESTDATA_DIR / "Calibration Cube.stl").read_bytes()
PACKAGE_PARTS = ["[Content_Types].xml", "_rels/.rels", "3D/3dmodel.model"]


@pytest.fixture
def stored(make_model, make_file):
    """An Artifact of ``payload`` in the active vault."""

    def build(payload: bytes, filename: str, ftype: str):
        get_backend().write_bytes(payload, filename)
        return make_file(
            make_model(filename.rsplit(".", 1)[0]),
            filename=filename,
            ftype=ftype,
            path=filename,
            size_bytes=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
        )

    return build


@pytest.fixture
def cube(stored):
    return stored(CUBE_STL, "cube.stl", "stl")


@pytest.fixture
def project(stored):
    return stored(build_3d_builder_component_project(), "project.3mf", "3mf")


def url(file) -> str:
    return f"/api/v1/files/{file.id}/canonical-3mf"


def canonical_jobs(db_session) -> list[Job]:
    return list(
        db_session.exec(
            select(Job).where(Job.kind == JobKind.DERIVATIVES_CANONICAL_3MF)
        ).all()
    )


@pytest.mark.usefixtures("canonical_3mf_writer")
class TestCanonical3mfDownload:
    def test_records_download_demand(self, client, auth_headers, cube, db_session):
        response = client.get(url(cube), headers=auth_headers)

        db_session.refresh(cube)
        assert response.status_code == 202, response.text
        assert response.json()["kind"] == "canonical_3mf"
        assert response.headers["cache-control"] == "private, no-store"
        assert cube.canonical_3mf_requested_at is not None

    def test_serves_an_stl_as_a_smaller_canonical_package(
        self, client: TestClient, auth_headers, cube
    ):
        client.get(url(cube), headers=auth_headers)
        drain_work()

        response = client.get(url(cube), headers=auth_headers)

        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith(
            "application/vnd.ms-package.3dmanufacturing-3dmodel+xml"
        )
        assert 'filename="cube.3mf"' in response.headers["content-disposition"]
        assert len(response.content) < len(CUBE_STL) / 2
        package = zipfile.ZipFile(io.BytesIO(response.content))
        assert package.namelist() == PACKAGE_PARTS
        source = trimesh.load_mesh(io.BytesIO(CUBE_STL), file_type="stl")
        converted = trimesh.load(
            io.BytesIO(response.content), file_type="3mf", force="mesh"
        )
        assert len(converted.faces) == len(source.faces)
        np.testing.assert_allclose(converted.bounds, source.bounds, atol=1e-6)

    def test_serves_the_placed_geometry_of_a_project(
        self, client, auth_headers, project
    ):
        client.get(url(project), headers=auth_headers)
        drain_work()

        response = client.get(url(project), headers=auth_headers)

        assert response.status_code == 200, response.text
        converted = trimesh.load(
            io.BytesIO(response.content), file_type="3mf", force="mesh"
        )
        np.testing.assert_allclose(
            converted.bounds, [[110, 220, 330], [112, 223, 334]], atol=1e-9
        )

    def test_keeps_the_original_artifact(self, client, auth_headers, cube):
        client.get(url(cube), headers=auth_headers)
        drain_work()

        original = client.get(f"/api/v1/files/{cube.id}/download", headers=auth_headers)

        assert original.status_code == 200, original.text
        assert original.content == CUBE_STL

    def test_shares_one_preparation_between_requests(
        self, client, auth_headers, cube, db_session
    ):
        first = client.get(url(cube), headers=auth_headers)
        second = client.get(url(cube), headers=auth_headers)
        drain_work()

        jobs = canonical_jobs(db_session)
        assert first.status_code == second.status_code == 202
        assert len(jobs) == 1
        assert jobs[0].attempts == 1

    def test_does_not_prepare_unrequested_artifacts(self, cube, db_session):
        source = DerivativeSource(group(JobKind.DERIVATIVES_CANONICAL_3MF))

        pending = source.pending(db_session, now=utcnow(), limit=10)

        assert pending == []

    def test_retains_an_invalid_source_refusal(
        self, client, auth_headers, stored, db_session
    ):
        broken = stored(b"solid broken\nfacet\nendsolid broken\n", "broken.stl", "stl")
        client.get(url(broken), headers=auth_headers)
        drain_work()
        first = client.get(url(broken), headers=auth_headers)
        drain_work()

        second = client.get(url(broken), headers=auth_headers)

        assert first.status_code == second.status_code == 422
        assert second.json() == first.json()
        assert second.json()["detail"] == "invalid_source"
        jobs = canonical_jobs(db_session)
        assert len(jobs) == 1 and jobs[0].attempts == 1

    def test_retains_a_required_extension_refusal(
        self, client, auth_headers, stored, db_session
    ):
        unsupported = stored(
            load_case("unknown-required-extension").payload, "unknown.3mf", "3mf"
        )
        client.get(url(unsupported), headers=auth_headers)
        drain_work()

        response = client.get(url(unsupported), headers=auth_headers)

        assert response.status_code == 422
        assert response.json()["detail"] == "unsupported_capability"
        db_session.refresh(unsupported)
        row = records.rows_for(db_session, unsupported)[DerivativeKind.CANONICAL_3MF]
        assert row.storage_key is None

    def test_refuses_a_mesh_over_the_face_budget(
        self, client, auth_headers, cube, monkeypatch
    ):
        monkeypatch.setitem(_overlay, "mesh_max_render_triangles", 100)
        client.get(url(cube), headers=auth_headers)
        drain_work()

        response = client.get(url(cube), headers=auth_headers)

        assert response.status_code == 422
        assert response.json()["detail"] == "resource_limit"

    def test_permits_explicit_retry(
        self, client, auth_headers, cube, db_session, make_derivative
    ):
        cube.canonical_3mf_requested_at = utcnow()
        db_session.add(cube)
        db_session.commit()
        make_derivative(
            cube,
            DerivativeKind.CANONICAL_3MF,
            state=DerivativeState.FAILED,
            failure_reason="resource_limit",
            attempts=99,
        )

        accepted = client.post(
            f"/api/v1/files/{cube.id}/derivatives/canonical_3mf/retry",
            headers=auth_headers,
        )
        drain_work()

        assert accepted.status_code == 202, accepted.text
        assert client.get(url(cube), headers=auth_headers).status_code == 200

    def test_refuses_formats_the_writer_cannot_read(
        self, client, auth_headers, stored, db_session
    ):
        gcode = stored(b"G28\n", "part.gcode", "gcode")

        response = client.get(url(gcode), headers=auth_headers)

        assert response.status_code == 404
        assert response.json()["detail"] == "unsupported_format"
        db_session.refresh(gcode)
        assert gcode.canonical_3mf_requested_at is None

    def test_honors_processing_policy(self, client, auth_headers, cube, db_session):
        from app.modules.derivatives.policy import SettingName, update

        update(db_session, {SettingName.MESH: False})

        response = client.get(url(cube), headers=auth_headers)

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "derivative_group_disabled"
        db_session.refresh(cube)
        assert cube.canonical_3mf_requested_at is None

    def test_denies_unauthenticated_download(self, client, cube, db_session):
        response = client.get(url(cube))

        assert response.status_code == 401
        db_session.refresh(cube)
        assert cube.canonical_3mf_requested_at is None

    def test_denies_download_without_collection_access(
        self, client, make_model, make_file, make_collection, make_user, db_session
    ):
        from tests.factories import bearer

        private = make_file(
            make_model("private-cube", collection=make_collection()),
            filename="private.stl",
            ftype="stl",
        )
        outsider = make_user()

        response = client.get(url(private), headers=bearer(outsider))

        assert response.status_code == 403
        db_session.refresh(private)
        assert private.canonical_3mf_requested_at is None


@pytest.mark.usefixtures("without_canonical_3mf_writer")
class TestCanonical3mfWithoutTheWriter:
    def test_reports_a_server_without_the_writer(
        self, client, auth_headers, cube, db_session
    ):
        response = client.get(url(cube), headers=auth_headers)

        assert response.status_code == 501
        assert response.json()["detail"] == "canonical_3mf_unavailable"
        db_session.refresh(cube)
        assert cube.canonical_3mf_requested_at is None
