"""The compact mesh the 3D viewer downloads instead of the STL.

Every mesh Artifact owes one ahead of the first view. A Job prepares the STL,
encodes it in a supervised worker through the native meshoptimizer encoder and
publishes it; the Model read then names a versioned URL the browser may keep
without revalidation. A server without the encoder owes none and the viewer
keeps reading the STL.
"""

from __future__ import annotations

import hashlib
import struct

import pytest
import trimesh
from fastapi.testclient import TestClient

from app.db.models import DerivativeKind, DerivativeState
from app.modules.derivatives import jobs as derivative_jobs
from app.modules.derivatives import records
from app.modules.storage.storage_backend.runtime import get_backend
from tests.fixtures.three_mf_projects import build_3d_builder_component_project
from tests.integration.api.v1._ingest_assertions import drain_work
from tests.paths import TESTDATA_DIR

CUBE_STL = (TESTDATA_DIR / "Calibration Cube.stl").read_bytes()
# Four triangles over four corners, written as text with negative zeros.
ASCII_TETRAHEDRON = b"""solid tetra
facet normal 0 0 -1
 outer loop
  vertex 0 0 0
  vertex 0 10 0
  vertex 10 0 0
 endloop
endfacet
facet normal 0 -1 0
 outer loop
  vertex -0 0 0
  vertex 10 0 0
  vertex 0 0 10
 endloop
endfacet
facet normal -1 0 0
 outer loop
  vertex 0 0 0
  vertex 0 0 10
  vertex 0 10 0
 endloop
endfacet
facet normal 1 1 1
 outer loop
  vertex 10 0 0
  vertex 0 10 0
  vertex 0 0 10
 endloop
endfacet
endsolid tetra
"""
# Every triangle collapses onto a line.
FLAT_STL = b"""solid flat
facet normal 0 0 1
 outer loop
  vertex 0 0 0
  vertex 1 0 0
  vertex 2 0 0
 endloop
endfacet
endsolid flat
"""


@pytest.fixture
def stored(make_model, make_file, db_session):
    """An Artifact of ``payload`` in the active vault, nudged as a commit does."""

    def build(payload: bytes, filename: str, ftype: str):
        get_backend().write_bytes(payload, filename)
        artifact = make_file(
            make_model(filename.rsplit(".", 1)[0]),
            filename=filename,
            ftype=ftype,
            path=filename,
            size_bytes=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
        )
        derivative_jobs.nudge_for(db_session, artifact)
        return artifact

    return build


def header(payload: bytes) -> dict[str, object]:
    """The fields ``backend/rust/src/viewer_mesh.rs`` documents."""
    magic, version, vertices, indices = struct.unpack_from("<4sIII", payload)
    lower = struct.unpack_from("<3f", payload, 16)
    extent = struct.unpack_from("<3f", payload, 28)
    flag, r, g, b = struct.unpack_from("<4B", payload, 40)
    vertex_bytes, index_bytes = struct.unpack_from("<II", payload, 44)
    assert len(payload) == 52 + vertex_bytes + index_bytes
    return {
        "magic": magic,
        "format": version,
        "vertices": vertices,
        "triangles": indices // 3,
        "lower": lower,
        "upper": tuple(lo + ex for lo, ex in zip(lower, extent, strict=True)),
        "color": (r, g, b) if flag else None,
    }


def mesh_url(client: TestClient, auth_headers, file) -> str | None:
    response = client.get(f"/api/v1/models/{file.model_id}", headers=auth_headers)
    assert response.status_code == 200, response.text
    (read,) = [f for f in response.json()["files"] if f["id"] == file.id]
    return read.get("viewer_mesh_url")


def share(client: TestClient, auth_headers, model_id: int) -> str:
    response = client.post(
        f"/api/v1/models/{model_id}/shares",
        json={"expires_in_days": 7, "allow_download": False},
        headers=auth_headers,
    )
    assert response.status_code == 200, response.text
    return response.json()["token"]


def account(client: TestClient, auth_headers) -> str:
    return str(client.get("/api/v1/auth/me", headers=auth_headers).json()["id"])


@pytest.mark.usefixtures("native_viewer_mesh")
class TestViewerMesh:
    def test_names_no_mesh_until_one_is_derived(self, client, auth_headers, stored):
        cube = stored(CUBE_STL, "cube.stl", "stl")

        assert mesh_url(client, auth_headers, cube) is None
        response = client.get(
            f"/api/v1/files/{cube.id}/viewer-mesh", headers=auth_headers
        )
        assert response.status_code == 404
        assert response.json()["detail"] == "viewer_mesh_not_ready"

    def test_serves_a_welded_mesh_smaller_than_the_stl(
        self, client, auth_headers, stored
    ):
        cube = stored(CUBE_STL, "cube.stl", "stl")
        drain_work()

        url = mesh_url(client, auth_headers, cube)
        assert url is not None and url.startswith(
            f"/api/v1/files/{cube.id}/viewer-mesh?v="
        )
        response = client.get(url, headers=auth_headers)

        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith(
            "application/vnd.printstash.viewer-mesh"
        )
        source = trimesh.load_mesh(
            trimesh.util.wrap_as_stream(CUBE_STL), file_type="stl", process=False
        )
        read = header(response.content)
        assert read["magic"] == b"PSVM" and read["format"] == 1
        assert read["triangles"] == len(source.faces)
        # Corners shared by neighbouring triangles are stored once.
        assert read["vertices"] < len(source.faces)
        assert read["color"] is None
        assert read["lower"] == pytest.approx(source.bounds[0], abs=1e-4)
        assert read["upper"] == pytest.approx(source.bounds[1], abs=1e-4)
        assert len(response.content) < len(CUBE_STL) / 3

    def test_keeps_the_versioned_url_of_this_account_without_revalidation(
        self, client, auth_headers, stored
    ):
        cube = stored(CUBE_STL, "cube.stl", "stl")
        drain_work()
        url = mesh_url(client, auth_headers, cube)
        assert url is not None

        owned = client.get(
            f"{url}&account={account(client, auth_headers)}", headers=auth_headers
        )
        unversioned = client.get(
            f"/api/v1/files/{cube.id}/viewer-mesh", headers=auth_headers
        )
        stale = client.get(
            f"/api/v1/files/{cube.id}/viewer-mesh?v=000000000000&account="
            f"{account(client, auth_headers)}",
            headers=auth_headers,
        )

        assert "immutable" in owned.headers["cache-control"]
        for response in (unversioned, stale):
            assert response.status_code == 200
            assert "immutable" not in response.headers["cache-control"]
            assert response.content == owned.content

    def test_encodes_an_ascii_stl(self, client, auth_headers, stored):
        tetra = stored(ASCII_TETRAHEDRON, "tetra.stl", "stl")
        drain_work()

        url = mesh_url(client, auth_headers, tetra)
        assert url is not None
        read = header(client.get(url, headers=auth_headers).content)

        assert (read["vertices"], read["triangles"]) == (4, 4)
        assert read["lower"] == pytest.approx((0, 0, 0))
        assert read["upper"] == pytest.approx((10, 10, 10))

    def test_encodes_the_placed_geometry_of_a_project(
        self, client, auth_headers, stored
    ):
        project = stored(build_3d_builder_component_project(), "project.3mf", "3mf")
        drain_work()

        url = mesh_url(client, auth_headers, project)
        assert url is not None
        read = header(client.get(url, headers=auth_headers).content)

        assert read["lower"] == pytest.approx((110, 220, 330), abs=1e-3)
        assert read["upper"] == pytest.approx((112, 223, 334), abs=1e-3)

    def test_records_a_mesh_without_area_as_a_lasting_failure(
        self, client, auth_headers, stored, db_session
    ):
        flat = stored(FLAT_STL, "flat.stl", "stl")
        drain_work()

        assert mesh_url(client, auth_headers, flat) is None
        db_session.refresh(flat)
        row = records.rows_for(db_session, flat)[DerivativeKind.VIEWER_MESH]
        assert row.state is DerivativeState.FAILED
        assert row.failure_reason == "no_geometry"
        assert row.next_attempt_at is None

    def test_a_share_link_names_the_mesh_under_its_own_path(
        self, client, auth_headers, stored
    ):
        cube = stored(CUBE_STL, "cube.stl", "stl")
        drain_work()
        token = share(client, auth_headers, cube.model_id)

        (read,) = client.get(f"/api/v1/share/{token}").json()["files"]

        assert read["viewer_mesh_url"].startswith(
            f"/api/v1/share/{token}/files/{cube.id}/viewer-mesh?v="
        )

    def test_a_share_link_serves_the_mesh_without_storing_it(
        self, client, auth_headers, stored
    ):
        cube = stored(CUBE_STL, "cube.stl", "stl")
        drain_work()
        token = share(client, auth_headers, cube.model_id)
        (read,) = client.get(f"/api/v1/share/{token}").json()["files"]

        # Even an `account` the server would honour privately caches nothing.
        shared = client.get(f"{read['viewer_mesh_url']}&account=1")
        private = client.get(mesh_url(client, auth_headers, cube), headers=auth_headers)

        assert shared.status_code == 200, shared.text
        assert shared.headers["cache-control"] == "private, no-store"
        assert shared.content == private.content

    def test_a_share_link_serves_no_mesh_of_another_model(
        self, client, auth_headers, stored
    ):
        shared = stored(CUBE_STL, "shared.stl", "stl")
        other = stored(CUBE_STL, "other.stl", "stl")
        drain_work()
        token = share(client, auth_headers, shared.model_id)

        response = client.get(f"/api/v1/share/{token}/files/{other.id}/viewer-mesh")

        assert response.status_code == 404

    def test_keeps_the_original_artifact(self, client, auth_headers, stored):
        cube = stored(CUBE_STL, "cube.stl", "stl")
        drain_work()

        original = client.get(f"/api/v1/files/{cube.id}/download", headers=auth_headers)

        assert original.content == CUBE_STL


@pytest.mark.usefixtures("without_native_viewer_mesh")
class TestWithoutTheEncoder:
    def test_owes_no_viewer_mesh(self, client, auth_headers, stored, db_session):
        cube = stored(CUBE_STL, "cube.stl", "stl")
        drain_work()

        db_session.refresh(cube)
        assert DerivativeKind.VIEWER_MESH not in {
            read.kind for read in records.read(db_session, cube)
        }
        assert mesh_url(client, auth_headers, cube) is None
        token = share(client, auth_headers, cube.model_id)
        (shared,) = client.get(f"/api/v1/share/{token}").json()["files"]
        assert "viewer_mesh_url" not in shared
        response = client.get(
            f"/api/v1/files/{cube.id}/viewer-mesh", headers=auth_headers
        )
        assert response.status_code == 404

    def test_keeps_serving_the_stl(self, client, auth_headers, stored):
        cube = stored(CUBE_STL, "cube.stl", "stl")
        drain_work()

        stl = client.get(f"/api/v1/files/{cube.id}/stl", headers=auth_headers)

        assert stl.status_code == 200
        assert stl.content == CUBE_STL
