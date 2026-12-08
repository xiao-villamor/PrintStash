"""E2E: G-code ingestion, end to end through the real pipeline.

Uploads a real OrcaSlicer fixture through the public ingest endpoint, waits for
the background job to finish, and asserts the model was persisted with parsed
slicer metadata. Re-uploading the same bytes must dedup by content hash rather
than create a second model.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import ssl
import struct
import zipfile
from contextlib import ExitStack

import httpx
import numpy as np
import pytest
import pytest_asyncio
import trimesh
from PIL import Image
from sqlmodel import select

from app.core.config import _overlay, settings
from app.db.models import ArtifactDerivative, GeometryFingerprint
from app.modules.derivatives import kinds
from app.schemas.orca import OrcaNativeContext
from tests.e2e._jobs import settle
from tests.factories import content
from tests.factories.geometry import tetrahedron, three_mf
from tests.factories.three_mf_pilot import load_case, opc_package
from tests.fixtures.three_mf_projects import (
    build_3d_builder_component_project,
    build_multi_plate_project,
    build_sliced_project,
)
from tests.paths import FIXTURES_DIR

FIXTURE = FIXTURES_DIR / "real_orca_ender3_benchy.gcode"


async def _setup_and_login(api, tmp_path) -> dict[str, str]:
    r = await api.post(
        "/api/v1/setup",
        json={
            "username": "owner",
            "password": "Password123",
            "storage_backend": "local",
            "data_dir": str(tmp_path / "files"),
            "thumb_dir": str(tmp_path / "thumbs"),
        },
    )
    assert r.status_code == 201, r.text
    # Storage backend is normally initialised in the app lifespan (not run here).
    from app.modules.storage.storage_backend.runtime import init_backend

    init_backend()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _upload(api, headers, *, model_name: str) -> dict:
    r = await api.post(
        "/api/v1/ingest/orca",
        files={"file": (FIXTURE.name, FIXTURE.read_bytes(), "text/plain")},
        data={"model_name": model_name},
        headers=headers,
    )
    assert r.status_code == 202, r.text
    return r.json()


async def _await_job(api, headers, job_id: str) -> dict:
    settle()
    r = await api.get(f"/api/v1/jobs/{job_id}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def _thumbnail_derivative(api, headers, file_id: int) -> dict:
    """The thumbnail's derivative row as the public API reports it."""
    listed = await api.get(f"/api/v1/files/{file_id}/derivatives", headers=headers)
    assert listed.status_code == 200, listed.text
    return next(row for row in listed.json() if row["kind"] == "thumbnail")


def _thumbnail_output(session, file_id: int) -> dict:
    """How the published thumbnail was made: its strategy and completeness."""
    row = session.exec(
        select(ArtifactDerivative).where(
            ArtifactDerivative.file_id == file_id,
            ArtifactDerivative.kind == "thumbnail",
        )
    ).one()
    return json.loads(row.output_json)


def _microfaceted_stl(columns: int = 420, rows: int = 420) -> bytes:
    """Build a connected non-planar surface whose sample is sub-pixel."""
    record = struct.Struct("<12fH")
    output = io.BytesIO()
    output.write(b"e2e-microfaceted-regression".ljust(80, b"\x00"))
    output.write(struct.pack("<I", 2 * columns * rows))

    def surface_z(x: float, y: float) -> float:
        return 4.0 * math.sin(x / 17.0) * math.cos(y / 19.0)

    for row in range(rows):
        y0, y1 = float(row), float(row + 1)
        for column in range(columns):
            x0, x1 = float(column), float(column + 1)
            z00 = surface_z(x0, y0)
            z10 = surface_z(x1, y0)
            z11 = surface_z(x1, y1)
            z01 = surface_z(x0, y1)
            output.write(
                record.pack(
                    0.0,
                    0.0,
                    1.0,
                    x0,
                    y0,
                    z00,
                    x1,
                    y0,
                    z10,
                    x1,
                    y1,
                    z11,
                    0,
                )
            )
            output.write(
                record.pack(
                    0.0,
                    0.0,
                    1.0,
                    x0,
                    y0,
                    z00,
                    x1,
                    y1,
                    z11,
                    x0,
                    y1,
                    z01,
                    0,
                )
            )
    return output.getvalue()


class TestOrcaLineage:
    @pytest.mark.asyncio
    async def test_direct_print_archives_the_selected_plate_as_a_revision(
        self, api, tmp_path, db_session
    ):
        from app.modules.printing.printer_hub import PrinterHub
        from app.modules.printing.printer_provider import MoonrakerProvider
        from tests.factories import build_printer

        headers = await _setup_and_login(api, tmp_path)
        printer = build_printer(db_session, moonraker_url="http://printer.example:7125")
        accepted = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("project.3mf", build_multi_plate_project(), "model/3mf")},
            data={"model_name": "Source project"},
            headers=headers,
        )
        source = await _await_job(api, headers, accepted.json()["job_id"])
        sliced = build_sliced_project()
        data = {
            "direct_print": json.dumps(
                {
                    "source_id": source["file_id"],
                    "plate_index": 2,
                    "plate_name": "Wall mount",
                    "printer_origin": "http://printer.example:7125",
                    "remote_filename": "prints/renamed.gcode.3mf",
                    "remote_modified": 1700000000.25,
                    "remote_size": len(sliced),
                }
            )
        }

        async def archive():
            response = await api.post(
                "/api/v1/ingest/orca",
                files={"file": ("requested.gcode.3mf", sliced, "model/3mf")},
                data=data,
                headers=headers,
            )
            assert response.status_code == 202, response.text
            return await _await_job(api, headers, response.json()["job_id"])

        revision = await archive()
        retry = await archive()
        assert revision["state"] == "completed", revision
        assert revision["model_id"] == source["model_id"]
        assert revision["file_id"] != source["file_id"]
        assert retry["file_id"] == revision["file_id"]
        activity = f"/api/v1/models/{source['model_id']}/print-jobs"
        assert (await api.get(activity, headers=headers)).json() == []

        first = {
            "job_id": "000001",
            "filename": "prints/renamed.gcode.3mf",
            "start_time": 1700000010.25,
            "end_time": 1700000020.25,
            "print_duration": 10,
            "status": "cancelled",
            "metadata": {"modified": 1700000000.25, "size": len(sliced)},
        }
        replay = {
            **first,
            "job_id": "000002",
            "start_time": 1700000030.25,
            "end_time": 1700000090.25,
            "print_duration": 60,
            "status": "completed",
        }
        history = [first, replay]

        def moonraker(request):
            assert request.url.path == "/server/history/list"
            assert request.url.params["limit"] == "100"
            return httpx.Response(200, json={"result": {"jobs": history}})

        hub = PrinterHub()
        provider = MoonrakerProvider(printer.moonraker_url)
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(moonraker)
        ) as upstream:
            provider.client._http_client = upstream
            await hub._refresh_direct_history(printer.id, provider)
            await hub._refresh_direct_history(printer.id, provider)

        jobs = (await api.get(activity, headers=headers)).json()
        assert len(jobs) == 2
        assert {
            (row["file_id"], row["state"], row["actual_duration_s"]) for row in jobs
        } == {
            (revision["file_id"], "cancelled", 10),
            (revision["file_id"], "completed", 60),
        }

    @pytest.mark.critical
    @pytest.mark.asyncio
    async def test_a_slice_becomes_a_revision_of_its_native_source(
        self, api, tmp_path
    ) -> None:
        headers = await _setup_and_login(api, tmp_path)
        source = await api.post(
            "/api/v1/ingest/model",
            files={
                "file": (
                    "3dbenchy.stl",
                    _microfaceted_stl(columns=2, rows=2),
                    "application/sla",
                )
            },
            data={"model_name": "3DBenchy"},
            headers=headers,
        )
        assert source.status_code == 202, source.text
        source_job = await _await_job(api, headers, source.json()["job_id"])
        context = {
            "version": 1,
            "classification": "single_object",
            "source": {
                "filename": "3dbenchy.stl",
                "object_count": 1,
                "instance_count": 1,
                "object_labels": [
                    {
                        "name": "3dbenchy.stl",
                        "object_id": "0",
                        "copy_index": 0,
                    }
                ],
            },
            "slicer": {"name": "OrcaSlicer", "version": "2.3.2"},
            "printer": {},
            "filaments": [],
            "process": {},
            "print_stats": {},
            "field_sources": {"source.filename": "gcode_object_label"},
        }

        sliced = await api.post(
            "/api/v1/ingest/orca",
            files={"file": (FIXTURE.name, FIXTURE.read_bytes(), "text/plain")},
            data={"native_context": json.dumps(context)},
            headers=headers,
        )
        assert sliced.status_code == 202, sliced.text
        slice_job = await _await_job(api, headers, sliced.json()["job_id"])
        detail = await api.get(
            f"/api/v1/models/{source_job['model_id']}", headers=headers
        )
        revision = next(
            row for row in detail.json()["files"] if row["id"] == slice_job["file_id"]
        )

        assert slice_job["model_id"] == source_job["model_id"]
        assert revision["revision_status"] == "needs_test"
        assert revision["metadata"][
            "native_context"
        ] == OrcaNativeContext.model_validate(context).model_dump(mode="json")


def _largest_component_fraction(mask: np.ndarray) -> float:
    """Return the dominant 8-connected component's share of visible pixels."""
    remaining = int(mask.sum())
    if remaining == 0:
        return 0.0
    visited = np.zeros(mask.shape, dtype=bool)
    largest = 0
    height, width = mask.shape
    for y, x in zip(*np.where(mask), strict=True):
        if visited[y, x]:
            continue
        visited[y, x] = True
        stack = [(int(y), int(x))]
        size = 0
        while stack:
            current_y, current_x = stack.pop()
            size += 1
            for delta_y in (-1, 0, 1):
                for delta_x in (-1, 0, 1):
                    next_y, next_x = current_y + delta_y, current_x + delta_x
                    if (
                        0 <= next_y < height
                        and 0 <= next_x < width
                        and mask[next_y, next_x]
                        and not visited[next_y, next_x]
                    ):
                        visited[next_y, next_x] = True
                        stack.append((next_y, next_x))
        largest = max(largest, size)
    return largest / remaining


def _embedded_3mf() -> tuple[bytes, tuple[int, int, int]]:
    """Build a valid small 3MF whose thumbnail is visually unmistakable."""
    color = (220, 40, 120)
    preview = io.BytesIO()
    Image.new("RGB", (32, 24), color).save(preview, format="PNG")
    model = b"""<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">
  <resources>
    <object id="1" type="model">
      <mesh>
        <vertices>
          <vertex x="0" y="0" z="0"/><vertex x="10" y="0" z="0"/>
          <vertex x="10" y="10" z="0"/><vertex x="0" y="10" z="0"/>
          <vertex x="0" y="0" z="10"/><vertex x="10" y="0" z="10"/>
          <vertex x="10" y="10" z="10"/><vertex x="0" y="10" z="10"/>
        </vertices>
        <triangles>
          <triangle v1="0" v2="1" v3="2"/><triangle v1="0" v2="2" v3="3"/>
          <triangle v1="4" v2="6" v3="5"/><triangle v1="4" v2="7" v3="6"/>
          <triangle v1="0" v2="4" v3="5"/><triangle v1="0" v2="5" v3="1"/>
          <triangle v1="1" v2="5" v3="6"/><triangle v1="1" v2="6" v3="2"/>
          <triangle v1="2" v2="6" v3="7"/><triangle v1="2" v2="7" v3="3"/>
          <triangle v1="4" v2="0" v3="3"/><triangle v1="4" v2="3" v3="7"/>
        </triangles>
      </mesh>
    </object>
  </resources>
  <build><item objectid="1"/></build>
</model>"""
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("3D/3dmodel.model", model)
        zf.writestr("Metadata/thumbnail.png", preview.getvalue())
    return archive.getvalue(), color


class TestMetadata:
    @pytest.mark.asyncio
    async def test_dxf_source_keeps_original_bytes_without_a_preview(
        self, api, tmp_path
    ):
        headers = await _setup_and_login(api, tmp_path)
        original = b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n"
        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("drawing.dxf", original, "image/vnd.dxf")},
            data={"model_name": "Drawing"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])
        assert job["state"] == "completed", job
        file_id = job["file_id"]
        # No preview renderer exists for drawings, so no derivative is owed:
        # nothing shows as pending, and nothing ever fails.
        derivatives = await api.get(
            f"/api/v1/files/{file_id}/derivatives", headers=headers
        )
        assert derivatives.status_code == 200, derivatives.text
        assert derivatives.json() == []
        downloaded = await api.get(f"/api/v1/files/{file_id}/download", headers=headers)
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.content == original

        repeated = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("drawing-copy.dxf", original, "image/vnd.dxf")},
            data={"model_name": "Drawing copy"},
            headers=headers,
        )
        assert repeated.status_code == 202, repeated.text
        duplicate_job = await _await_job(api, headers, repeated.json()["job_id"])
        assert duplicate_job["state"] == "completed", duplicate_job
        models = (await api.get("/api/v1/models", headers=headers)).json()
        assert (
            len([model for model in models if model["name"].startswith("Drawing")]) == 1
        )

    @pytest.mark.critical
    @pytest.mark.asyncio
    async def test_a_repeated_gcode_upload_dedupes_by_content_hash(
        self, api, tmp_path, e2e_db
    ):
        headers = await _setup_and_login(api, tmp_path)

        job = await _await_job(
            api, headers, (await _upload(api, headers, model_name="Benchy"))["job_id"]
        )
        assert job["state"] == "completed", job

        # The model now exists and is listable.
        listing = await api.get("/api/v1/models", headers=headers)
        assert listing.status_code == 200, listing.text
        models = listing.json()
        assert any(m["name"] == "Benchy" for m in models), models

        # Parsed slicer metadata is attached to the persisted file.
        from sqlmodel import select

        from app.db.models import Metadata

        meta = e2e_db.exec(select(Metadata)).first()
        assert meta is not None, "expected extracted metadata row"
        # The OrcaSlicer benchy fixture carries a real layer height + slicer name.
        assert (meta.slicer_name or "").lower().startswith(
            "orca"
        ) or meta.layer_height_mm

        # Re-uploading identical bytes dedups by content hash (no second model).
        dup = await _await_job(
            api,
            headers,
            (await _upload(api, headers, model_name="Benchy Copy"))["job_id"],
        )
        assert dup["state"] in ("duplicate", "completed"), dup
        listing2 = (await api.get("/api/v1/models", headers=headers)).json()
        benchies = [m for m in listing2 if m["name"] in ("Benchy", "Benchy Copy")]
        assert len(benchies) == 1, f"dedup failed, got {benchies}"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "file_type", ["stl", "obj", "glb", "ply"], ids=["stl", "obj", "glb", "ply"]
    )
    async def test_retains_full_geometry_with_smaller_previews(
        self, api, tmp_path, e2e_db, monkeypatch, file_type
    ):
        from tests.factories.geometry import tetrahedron

        monkeypatch.setitem(_overlay, "model_thumbnail_width", 512)
        mesh = tetrahedron()
        source = {
            "stl": mesh.export(file_type="stl"),
            "obj": mesh.export(file_type="obj").encode(),
            "glb": mesh.export(file_type="glb"),
            "ply": mesh.export(file_type="ply"),
        }[file_type]
        headers = await _setup_and_login(api, tmp_path)
        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={
                "file": (
                    f"small-preview.{file_type}",
                    source,
                    "application/octet-stream",
                )
            },
            data={"model_name": "Small preview"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])
        assert job["state"] == "completed", job
        file_id = job["file_id"]
        assert (await _thumbnail_derivative(api, headers, file_id))["state"] == "ready"
        assert _thumbnail_output(e2e_db, file_id)["complete"] is True
        from app.db.models import Metadata

        metadata = e2e_db.exec(
            select(Metadata).where(Metadata.file_id == file_id)
        ).one()
        assert metadata.triangle_count == 4
        original = await api.get(f"/api/v1/files/{file_id}/download", headers=headers)
        assert original.status_code == 200
        assert original.content == source
        thumbnail = await api.get(f"/api/v1/files/{file_id}/thumbnail", headers=headers)
        assert thumbnail.status_code == 200
        chunks = []
        offset = 12
        while offset < len(thumbnail.content):
            chunks.append(thumbnail.content[offset : offset + 4])
            size = int.from_bytes(thumbnail.content[offset + 4 : offset + 8], "little")
            offset += 8 + size + size % 2
        assert b"VP8 " in chunks  # The color payload uses the lossy bitstream.
        with Image.open(io.BytesIO(thumbnail.content)) as image:
            assert image.size == (512, 384)
            alpha = image.convert("RGBA").getchannel("A")
            assert alpha.getextrema() == (0, 255)
            left, top, right, bottom = alpha.getbbox()
            assert 0 < left < right < 512
            assert 0 < top < bottom < 384

    @pytest.mark.asyncio
    async def test_renders_new_covers_at_the_configured_supersample(
        self, api, tmp_path, e2e_db, monkeypatch
    ):
        """Settings → Previews → Supersampling changes how new covers are sampled."""
        from printstash_core.mesh.preview_profile import ThumbnailSupersample

        from app.modules.media import mesh_render
        from app.modules.media.visual_loading import load_visual_mesh
        from tests.factories.geometry import tetrahedron

        monkeypatch.setitem(_overlay, "model_thumbnail_width", 640)
        source = tetrahedron().export(file_type="stl")
        headers = await _setup_and_login(api, tmp_path)
        configured = await api.put(
            "/api/v1/config",
            json={"model_thumbnail_supersample": "1.5x"},
            headers=headers,
        )
        assert configured.status_code == 200, configured.text
        assert configured.json()["model_thumbnail_supersample"] == "1.5x"

        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("sampled.stl", source, "application/octet-stream")},
            data={"model_name": "Sampled"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])
        assert job["state"] == "completed", job
        file_id = job["file_id"]
        assert (await _thumbnail_derivative(api, headers, file_id))["state"] == "ready"
        thumbnail = await api.get(f"/api/v1/files/{file_id}/thumbnail", headers=headers)
        assert thumbnail.status_code == 200
        with Image.open(io.BytesIO(thumbnail.content)) as image:
            assert image.size == (640, 480)
            served = np.asarray(image.convert("RGBA"))[..., 3]

        path = tmp_path / "sampled.stl"
        path.write_bytes(source)

        def alpha(supersample: ThumbnailSupersample) -> np.ndarray:
            monkeypatch.setitem(_overlay, "model_thumbnail_supersample", supersample)
            cover = mesh_render.render_mesh_thumbnail(
                load_visual_mesh(path, ".stl"),
                path.name,
                640,
                480,
                output_format="WEBP",
            )
            assert cover is not None
            with Image.open(io.BytesIO(cover)) as image:
                return np.asarray(image.convert("RGBA"))[..., 3]

        # WebP keeps alpha losslessly: edge coverage identifies the sampling.
        np.testing.assert_array_equal(served, alpha(ThumbnailSupersample.X1_5))
        assert not np.array_equal(served, alpha(ThumbnailSupersample.X2))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("file_type", ["gltf", "3dm", "fbx"])
    async def test_previews_an_exchange_format_in_millimetres(
        self, api, tmp_path, e2e_db, file_type
    ):
        """glTF, Rhino and FBX each name their unit; the stored geometry is in mm."""
        import trimesh

        from tests.factories.geometry import fbx_cube_ascii, gltf_embedded, rhino_cube

        source = {
            # Every source describes a 10 mm cube in its own unit.
            "gltf": lambda: gltf_embedded(
                trimesh.creation.box(extents=[0.01, 0.01, 0.01])
            ),
            "3dm": lambda: rhino_cube(unit="Centimeters"),
            "fbx": lambda: fbx_cube_ascii(unit_scale=1.0),
        }[file_type]()
        headers = await _setup_and_login(api, tmp_path)
        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={"file": (f"cube.{file_type}", source, "application/octet-stream")},
            data={"model_name": f"Cube {file_type}"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])
        assert job["state"] == "completed", job
        file_id = job["file_id"]

        assert (await _thumbnail_derivative(api, headers, file_id))["state"] == "ready"
        from app.db.models import Metadata

        metadata = e2e_db.exec(
            select(Metadata).where(Metadata.file_id == file_id)
        ).one()
        assert metadata.triangle_count == 12
        assert metadata.volume_mm3 == pytest.approx(1000.0, rel=1e-3)

    @pytest.mark.asyncio
    async def test_over_cap_mesh_upload_has_a_visible_thumbnail(
        self, api, tmp_path, e2e_db, monkeypatch
    ):
        """The headline #67 flow persists a useful fallback through the real API."""
        monkeypatch.setitem(_overlay, "mesh_max_render_triangles", 1_000)
        stl = _microfaceted_stl()
        headers = await _setup_and_login(api, tmp_path)

        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("issue-67-dense.stl", stl, "application/sla")},
            data={"model_name": "Issue 67 Dense"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])

        assert job["state"] == "completed", job
        file_id = job["file_id"]
        assert (await _thumbnail_derivative(api, headers, file_id))["state"] == "ready"
        # Over the render cap, the thumbnail is a bounded fallback, not a full render.
        assert _thumbnail_output(e2e_db, file_id)["strategy"] in {
            "streaming",
            "fallback",
        }
        thumbnail = await api.get(f"/api/v1/files/{file_id}/thumbnail", headers=headers)
        assert thumbnail.status_code == 200, thumbnail.text
        assert thumbnail.headers["content-type"] == "image/webp"

        with Image.open(io.BytesIO(thumbnail.content)) as image:
            pixels = np.asarray(image.convert("RGBA"))
        visible = pixels[:, :, 3] > 20
        assert visible.mean() > 0.08
        assert _largest_component_fraction(visible) > 0.75
        assert float(pixels[:, :, :3][visible].std()) > 8.0

    @pytest.mark.asyncio
    async def test_3mf_upload_persists_embedded_preview(
        self, api, tmp_path, e2e_db, monkeypatch
    ):
        """The public ingest flow normalizes a valid embedded 3MF preview."""
        # Force the safe over-cap branch: geometry is intentionally skipped, while
        # the valid embedded image must still bypass any mesh rasterization.
        monkeypatch.setitem(_overlay, "mesh_max_render_triangles", 1)
        archive, color = _embedded_3mf()
        headers = await _setup_and_login(api, tmp_path)

        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("embedded-preview.3mf", archive, "model/3mf")},
            data={"model_name": "Embedded Preview"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])

        assert job["state"] == "completed", job
        derivative = await _thumbnail_derivative(api, headers, job["file_id"])
        assert derivative["state"] == "ready", derivative
        assert _thumbnail_output(e2e_db, job["file_id"])["strategy"] == "embedded"
        thumbnail = await api.get(
            f"/api/v1/files/{job['file_id']}/thumbnail", headers=headers
        )
        assert thumbnail.status_code == 200, thumbnail.text
        assert thumbnail.headers["content-type"] == "image/webp"

        with Image.open(io.BytesIO(thumbnail.content)) as image:
            pixels = np.asarray(image.convert("RGBA"))
        width = int(settings.model_thumbnail_width)
        assert image.size == (width, round(width * 3 / 4))
        assert pixels[0, 0, 3] == 0
        np.testing.assert_allclose(
            pixels[image.height // 2, image.width // 2, :3], color, atol=3
        )
        assert pixels[:, :, 3].mean() > 100

    @pytest.mark.asyncio
    async def test_a_3mf_that_repeats_one_part_beyond_the_budget_keeps_its_preview(
        self, api, tmp_path, e2e_db, monkeypatch
    ):
        """#259: a small project that expands past the budget cannot take the API down.

        400 placements of a 4-face part are ~25 KiB of XML, which the size
        estimate prices far under the 1,000-face budget. The derivative runs in
        a disposable worker, so whatever the loader does with it, the upload
        completes, the slicer's own preview is published, and the API goes on
        answering.
        """
        monkeypatch.setitem(_overlay, "mesh_max_render_triangles", 1000)
        monkeypatch.setitem(_overlay, "mesh_memory_budget_fraction", 0)
        color = (220, 40, 120)
        preview = io.BytesIO()
        Image.new("RGB", (32, 24), color).save(preview, format="PNG")
        placements = tuple((1, f"1 0 0 0 1 0 0 0 1 {i * 5} 0 0") for i in range(400))
        archive = three_mf(
            build=placements, extras={"Metadata/thumbnail.png": preview.getvalue()}
        )
        headers = await _setup_and_login(api, tmp_path)

        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("plate.3mf", archive, "model/3mf")},
            data={"model_name": "Repeated Part"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])

        assert job["state"] == "completed", job
        derivative = await _thumbnail_derivative(api, headers, job["file_id"])
        assert derivative["state"] == "ready", derivative
        assert _thumbnail_output(e2e_db, job["file_id"])["strategy"] == "embedded"
        thumbnail = await api.get(
            f"/api/v1/files/{job['file_id']}/thumbnail", headers=headers
        )
        assert thumbnail.status_code == 200, thumbnail.text
        assert (await api.get("/api/v1/health")).status_code == 200

    @pytest.mark.asyncio
    async def test_a_3mf_whose_parts_are_placed_by_transform_previews_correctly(
        self, api, tmp_path, e2e_db
    ):
        """The whole 3MF path, from upload to STL, through the real app.

        A 3MF written by 3D Builder stores one mesh at the origin and positions it
        through a nested build/component graph. Every layer between the upload and
        the viewer has to carry that placement — ingestion, the conversion, the
        content-addressed cache, the route — and any one of them dropping it
        serves a part at 0,0,0 with no error to explain it. Only the e2e tier
        exercises all four together.
        """
        headers = await _setup_and_login(api, tmp_path)

        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={
                "file": (
                    "3d-builder-component.3mf",
                    build_3d_builder_component_project(),
                    "model/3mf",
                )
            },
            data={"model_name": "3D Builder Component"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])
        assert job["state"] == "completed", job

        accepted = await api.get(f"/api/v1/files/{job['file_id']}/stl", headers=headers)
        assert accepted.status_code == 202, accepted.text
        settle()

        response = await api.get(f"/api/v1/files/{job['file_id']}/stl", headers=headers)

        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("application/sla")
        mesh = trimesh.load_mesh(
            io.BytesIO(response.content), file_type="stl", process=False
        )
        np.testing.assert_allclose(
            mesh.bounds,
            np.asarray([[110.0, 220.0, 330.0], [112.0, 223.0, 334.0]]),
            atol=1e-5,
        )


class TestThreeMFCapabilities:
    @pytest.mark.asyncio
    async def test_required_extension_refusal_preserves_independent_artifacts(
        self, api, tmp_path, e2e_db
    ):
        preview = io.BytesIO()
        color = (220, 40, 120)
        Image.new("RGB", (32, 24), color).save(preview, format="PNG")
        payload = opc_package(
            load_case("unknown-required-extension").payload,
            mutations={"Metadata/thumbnail.png": preview.getvalue()},
        )
        headers = await _setup_and_login(api, tmp_path)
        configured = await api.patch(
            "/api/v1/similarity/settings",
            headers=headers,
            json={"enabled": True, "fingerprint_on_ingest": True},
        )
        assert configured.status_code == 200, configured.text
        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("unsupported.3mf", payload, "model/3mf")},
            data={"model_name": "Unsupported required extension"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])
        assert job["state"] == "completed", job
        file_id = job["file_id"]
        derivatives = await api.get(
            f"/api/v1/files/{file_id}/derivatives", headers=headers
        )
        assert derivatives.status_code == 200, derivatives.text
        metadata = next(row for row in derivatives.json() if row["kind"] == "metadata")
        assert metadata["state"] == "failed", metadata
        assert metadata["failure_reason"] == "unsupported_capability"
        fingerprint = e2e_db.exec(
            select(GeometryFingerprint).where(GeometryFingerprint.file_id == file_id)
        ).one()
        assert fingerprint.state == "unsupported"
        assert fingerprint.failure_code == "unsupported_3mf_capability"
        assert fingerprint.physical_hash_0 is None
        assert fingerprint.face_count is None
        thumbnail = await _thumbnail_derivative(api, headers, file_id)
        assert thumbnail["state"] == "ready", thumbnail
        assert _thumbnail_output(e2e_db, file_id)["strategy"] == "embedded"
        image_response = await api.get(
            f"/api/v1/files/{file_id}/thumbnail", headers=headers
        )
        assert image_response.status_code == 200, image_response.text
        with Image.open(io.BytesIO(image_response.content)) as image:
            np.testing.assert_allclose(
                image.convert("RGB").getpixel((image.width // 2, image.height // 2)),
                color,
                atol=3,
            )
        accepted = await api.get(f"/api/v1/files/{file_id}/stl", headers=headers)
        assert accepted.status_code == 202, accepted.text
        settle()
        refused = await api.get(f"/api/v1/files/{file_id}/stl", headers=headers)
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == "unsupported_capability"
        original = await api.get(f"/api/v1/files/{file_id}/download", headers=headers)
        assert original.status_code == 200, original.text
        assert original.content == payload
        still_ready = await api.get(
            f"/api/v1/files/{file_id}/thumbnail", headers=headers
        )
        assert still_ready.status_code == 200, still_ready.text
        assert still_ready.content == image_response.content


async def _sample(api, name: str, labels: dict[str, str]) -> float:
    from prometheus_client.parser import text_string_to_metric_families

    response = await api.get("/metrics")
    assert response.status_code == 200, response.text
    values = [
        sample.value
        for family in text_string_to_metric_families(response.text)
        for sample in family.samples
        if sample.name == name and sample.labels == labels
    ]
    # Prometheus publishes a labelled series only once it has been observed.
    return values[0] if values else 0.0


class TestThreeMFAdmission:
    @pytest.mark.asyncio
    async def test_a_small_3mf_derives_under_a_sized_native_claim(
        self, api, tmp_path, e2e_db
    ):
        """A countable package no longer reserves the whole native pool.

        Its admission is weighted by its bounded structure, so a second small
        package can run beside it; the guarded worker still completes both
        outputs under that smaller hard ceiling.
        """
        counted = (
            "printstash_mesh_estimate_duration_seconds_count",
            {"basis": "counted"},
        )
        sized = (
            "printstash_mesh_admission_requested_bytes_bucket",
            {"outcome": "admitted", "le": "1.073741824e+09"},
        )
        headers = await _setup_and_login(api, tmp_path)
        counted_before = await _sample(api, *counted)
        sized_before = await _sample(api, *sized)

        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("part.3mf", three_mf(), "model/3mf")},
            data={"model_name": "Sized claim"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])
        assert job["state"] == "completed", job
        thumbnail = await _thumbnail_derivative(api, headers, job["file_id"])

        assert thumbnail["state"] == "ready", thumbnail
        derivatives = await api.get(
            f"/api/v1/files/{job['file_id']}/derivatives", headers=headers
        )
        metadata = next(row for row in derivatives.json() if row["kind"] == "metadata")
        assert metadata["state"] == "ready", metadata
        assert await _sample(api, *counted) > counted_before
        assert await _sample(api, *sized) > sized_before


class TestStepAdmission:
    @pytest.mark.asyncio
    async def test_a_step_derives_under_the_optimistic_claim(
        self, api, tmp_path, e2e_db
    ):
        """A STEP part no longer reserves the whole native pool up front.

        It is admitted under the optimistic claim and its worker completes
        both outputs inside it; only a part that does not fit runs again.
        """
        optimistic = (
            "printstash_mesh_admission_requested_bytes_bucket",
            {"outcome": "admitted", "le": "1.073741824e+09"},
        )
        escalated = (
            "printstash_mesh_escalations_total",
            {"file_type": "stp", "reason": "resource_limit"},
        )
        headers = await _setup_and_login(api, tmp_path)
        optimistic_before = await _sample(api, *optimistic)
        escalated_before = await _sample(api, *escalated)

        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={
                "file": (
                    "part.stp",
                    (FIXTURES_DIR / "cascadio_material.stp").read_bytes(),
                    "model/step",
                )
            },
            data={"model_name": "STEP admission"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])
        thumbnail = await _thumbnail_derivative(api, headers, job["file_id"])

        assert thumbnail["state"] == "ready", thumbnail
        assert await _sample(api, *optimistic) > optimistic_before
        assert await _sample(api, *escalated) == escalated_before


class TestStepTessellation:
    @pytest.mark.asyncio
    async def test_a_step_is_derived_at_its_own_recipes(self, api, tmp_path, e2e_db):
        """STEP outputs carry the 0.05 mm tessellation's recipes."""
        headers = await _setup_and_login(api, tmp_path)

        enabled = await api.put(
            "/api/v1/config",
            headers=headers,
            json={"derivatives_previews_enabled": True},
        )
        assert enabled.status_code == 200, enabled.text

        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={
                "file": (
                    "part.stp",
                    (FIXTURES_DIR / "cascadio_material.stp").read_bytes(),
                    "model/step",
                )
            },
            data={"model_name": "STEP recipes"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])
        derivatives = await api.get(
            f"/api/v1/files/{job['file_id']}/derivatives", headers=headers
        )

        assert {
            row["kind"]: (row["state"], row["recipe_version"])
            for row in derivatives.json()
        } == {
            "metadata": ("ready", kinds.STEP_GEOMETRY_RECIPE),
            "previews": ("ready", kinds.PREVIEWS_RECIPE),
            "thumbnail": ("ready", kinds.STEP_THUMBNAIL_RECIPE),
        }


class TestThreeMFReader:
    @pytest.mark.asyncio
    async def test_a_3mf_is_derived_at_its_own_recipes(self, api, tmp_path, e2e_db):
        """An embedded cover still publishes the geometry and enabled multi-angle views."""
        headers = await _setup_and_login(api, tmp_path)

        enabled = await api.put(
            "/api/v1/config",
            headers=headers,
            json={"derivatives_previews_enabled": True},
        )
        assert enabled.status_code == 200, enabled.text

        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={
                "file": (
                    "part.3mf",
                    three_mf(extras={"Metadata/thumbnail.png": content.png()}),
                    "model/3mf",
                )
            },
            data={"model_name": "lib3mf recipes"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])
        derivatives = await api.get(
            f"/api/v1/files/{job['file_id']}/derivatives", headers=headers
        )

        assert {
            row["kind"]: (row["state"], row["recipe_version"])
            for row in derivatives.json()
        } == {
            "metadata": ("ready", kinds.THREE_MF_GEOMETRY_RECIPE),
            "plates": ("skipped", kinds.PLATES_RECIPE),
            "project_profile": ("skipped", kinds.PROJECT_PROFILE_RECIPE),
            "previews": ("ready", kinds.PREVIEWS_RECIPE),
            "thumbnail": ("ready", kinds.THREE_MF_THUMBNAIL_RECIPE),
        }
        assert _thumbnail_output(e2e_db, job["file_id"])["strategy"] == "embedded"

    @pytest.mark.asyncio
    async def test_a_3mf_is_measured_in_single_precision(self, api, tmp_path, e2e_db):
        """lib3mf reads each coordinate as the nearest float32 to its text."""
        mesh = tetrahedron()
        mesh.vertices += 0.1
        headers = await _setup_and_login(api, tmp_path)

        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("offset.3mf", three_mf(meshes={1: mesh}), "model/3mf")},
            data={"model_name": "lib3mf precision"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])
        model = await api.get(f"/api/v1/models/{job['model_id']}", headers=headers)
        (artifact,) = model.json()["files"]

        assert artifact["metadata"]["bbox_x_mm"] == float(np.float32(10.1)) - float(
            np.float32(0.1)
        )


class TestThreeMFPlates:
    @pytest.mark.asyncio
    async def test_a_multi_plate_project_is_shown_one_plate_at_a_time(
        self, api, tmp_path, e2e_db
    ):
        """Upload to plates to the viewer mesh, through the real app.

        The model page lists the plates the slicer saved and shows one by
        keeping the viewer mesh's triangles over that plate's rectangle. The
        rectangles come from the plates derivative and the triangles from the
        viewer conversion, so only this tier proves they agree: each plate's
        rectangle holds exactly the cube the slicer put on it.
        """
        headers = await _setup_and_login(api, tmp_path)
        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("rack.3mf", build_multi_plate_project(), "model/3mf")},
            data={"model_name": "Shoe rack"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])
        assert job["state"] == "completed", job
        accepted = await api.get(f"/api/v1/files/{job['file_id']}/stl", headers=headers)
        assert accepted.status_code == 202, accepted.text
        settle()

        plates = await api.get(
            f"/api/v1/files/{job['file_id']}/plates", headers=headers
        )
        viewer = await api.get(f"/api/v1/files/{job['file_id']}/stl", headers=headers)

        assert plates.status_code == 200, plates.text
        assert [
            (plate["number"], plate["name"]) for plate in plates.json()["plates"]
        ] == [(1, "Main parts"), (2, "Wall mount")]
        mesh = trimesh.load_mesh(io.BytesIO(viewer.content), file_type="stl")
        centroids = mesh.triangles_center
        assert [
            int(
                np.count_nonzero(
                    (centroids[:, 0] >= plate["region"]["min_x"])
                    & (centroids[:, 0] <= plate["region"]["max_x"])
                    & (centroids[:, 1] >= plate["region"]["min_y"])
                    & (centroids[:, 1] <= plate["region"]["max_y"])
                )
            )
            for plate in plates.json()["plates"]
        ] == [12, 12]
        image = await api.get(plates.json()["plates"][1]["image_url"], headers=headers)
        assert (image.status_code, image.headers["content-type"]) == (200, "image/png")


class TestSlicedPlates:
    @pytest.mark.asyncio
    async def test_attaches_sliced_archive_to_uploaded_source(
        self, api, superuser_headers
    ):
        source = await api.post(
            "/api/v1/ingest/model",
            headers=superuser_headers,
            files={
                "file": (
                    "part.stl",
                    _microfaceted_stl(columns=2, rows=2),
                    "application/sla",
                )
            },
        )
        assert source.status_code == 202, source.text
        source_job = await _await_job(api, superuser_headers, source.json()["job_id"])
        model = (
            await api.get(
                f"/api/v1/models/{source_job['model_id']}", headers=superuser_headers
            )
        ).json()
        sliced = await api.post(
            "/api/v1/ingest/orca",
            headers=superuser_headers,
            files={"file": ("part.gcode.3mf", build_sliced_project(), "model/3mf")},
            data={"source_hash": model["hash"]},
        )
        assert sliced.status_code == 202, sliced.text
        sliced_job = await _await_job(api, superuser_headers, sliced.json()["job_id"])
        assert sliced_job["state"] == "completed", sliced_job
        assert sliced_job["model_id"] == model["id"]
        updated = (
            await api.get(f"/api/v1/models/{model['id']}", headers=superuser_headers)
        ).json()
        assert sorted(row["file_type"] for row in updated["files"]) == ["gcode", "stl"]
        revision = next(row for row in updated["files"] if row["file_type"] == "gcode")
        assert revision["gcode_revision_number"] == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("delivery", ["send", "queue", "batch", "later"])
    async def test_prints_selected_sliced_revision(
        self, api, superuser_headers, e2e_db, delivery
    ):
        from app.db.models import PrinterFile, PrintJob
        from app.modules.printing.printer_jobs import dispatch_next
        from app.modules.printing.printer_provider import (
            build_provider_registry,
            get_provider_client,
        )
        from tests.factories import build_printer
        from tests.fakes.mock_printer import create_app
        from tests.fakes.server import start_server

        content = build_sliced_project(plate_numbers=(2, 10))
        uploaded = await api.post(
            "/api/v1/ingest/model",
            headers=superuser_headers,
            files={"file": ("project.gcode.3mf", content, "model/3mf")},
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, superuser_headers, uploaded.json()["job_id"])
        assert job["state"] == "completed", job
        model = (
            await api.get(
                f"/api/v1/models/{job['model_id']}", headers=superuser_headers
            )
        ).json()
        (revision,) = model["files"]
        assert revision["file_type"] == "gcode"
        assert revision["gcode_revision_number"] == 1
        assert revision["is_recommended"] is True
        emulator, state = create_app()
        running = start_server(emulator)
        try:
            printer = build_printer(e2e_db, moonraker_url=running.base_url)
            payload = {"file_id": revision["id"], "plate_index": 10}
            if delivery in {"send", "later"}:
                result = await api.post(
                    f"/api/v1/printers/{printer.id}/send",
                    headers=superuser_headers,
                    json={**payload, "start_print": delivery == "send"},
                )
                assert result.status_code == 200, result.text
                printed = result.json()
                if delivery == "later":
                    result = await api.post(
                        f"/api/v1/printers/{printer.id}/start",
                        headers=superuser_headers,
                        json={
                            "file_id": revision["id"],
                            "remote_filename": printed["remote_filename"],
                        },
                    )
                    assert result.status_code == 200, result.text
                    printed = result.json()
            else:
                payload.update({"strategy": "manual", "printer_id": printer.id})
                if delivery == "batch":
                    payload["quantity"] = 2
                result = await api.post(
                    "/api/v1/fleet/batches"
                    if delivery == "batch"
                    else "/api/v1/fleet/queue",
                    headers=superuser_headers,
                    json=payload,
                )
                assert result.status_code == 201, result.text
                registry = build_provider_registry()
                dispatched = await dispatch_next(
                    lambda row: get_provider_client(row, registry=registry)
                )
                assert dispatched is not None
                e2e_db.expire_all()
                row = e2e_db.get(PrintJob, dispatched)
                assert row is not None
                assert row.state.value == "started", row.error
                printed = row.model_dump()
            assert printed["plate_index"] == 10
            history = await api.get(
                f"/api/v1/models/{model['id']}/print-jobs", headers=superuser_headers
            )
            assert history.status_code == 200
            recorded = next(row for row in history.json() if row["id"] == printed["id"])
            assert recorded["identity"]["plate_index"] == 10
            assert (
                recorded["toolpath_preview_url"]
                == f"/api/v1/files/{revision['id']}/embedded-gcode?plate_index=10"
            )
            remote = printed["remote_filename"]
            with zipfile.ZipFile(io.BytesIO(content)) as package:
                assert state.file_contents[remote] == package.read(
                    "Metadata/plate_10.gcode"
                )
            assert remote.endswith(".gcode")
            assert "plate-10" in remote
            inventory = e2e_db.exec(
                select(PrinterFile).where(
                    PrinterFile.printer_id == printer.id,
                    PrinterFile.remote_filename == remote,
                )
            ).one()
            assert inventory.plate_index == 10
            assert inventory.size_bytes == len(state.file_contents[remote])
            assert (
                inventory.sha256
                == hashlib.sha256(state.file_contents[remote]).hexdigest()
            )
        finally:
            running.stop()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "filename", ["sliced.gcode.3mf", "sliced.3mf"], ids=["gcode-3mf", "3mf"]
    )
    async def test_previews_each_uploaded_plate(self, api, tmp_path, filename):
        headers = await _setup_and_login(api, tmp_path)
        content = build_sliced_project(plate_numbers=(2, 10))
        upload = await api.post(
            "/api/v1/ingest/model",
            files={"file": (filename, content, "model/3mf")},
            data={"model_name": "Sliced project"},
            headers=headers,
        )
        assert upload.status_code == 202, upload.text
        job = await _await_job(api, headers, upload.json()["job_id"])
        assert job["state"] == "completed", job
        model = await api.get(f"/api/v1/models/{job['model_id']}", headers=headers)
        file_id = model.json()["files"][0]["id"]

        listing = await api.get(
            f"/api/v1/files/{file_id}/gcode-plates", headers=headers
        )
        first = await api.get(
            f"/api/v1/files/{file_id}/embedded-gcode?plate_index=2", headers=headers
        )
        second = await api.get(
            f"/api/v1/files/{file_id}/embedded-gcode?plate_index=10", headers=headers
        )
        original = await api.get(f"/api/v1/files/{file_id}/download", headers=headers)

        assert listing.status_code == 200, listing.text
        assert listing.json()["plates"] == [2, 10]
        assert listing.json()["identities"] == []
        assert first.status_code == 200, first.text
        assert second.status_code == 200, second.text
        assert "plate 2\n" in first.text
        assert "plate 10\n" in second.text
        assert first.content != second.content
        assert original.content == content


class TestHardlinklessStaging:
    @pytest.mark.asyncio
    async def test_uploads_with_visible_staging_degradation(
        self, api, tmp_path, monkeypatch
    ):
        import errno
        import os

        from tests.factories import content

        def unsupported(*args, **kwargs):
            raise OSError(errno.EPERM, "no hard links")

        monkeypatch.setattr(os, "link", unsupported)
        headers = await _setup_and_login(api, tmp_path)
        health = await api.get("/api/v1/health/details", headers=headers)
        storage = health.json()["components"]["storage"]
        assert storage["diagnostics"]["staging"]["hardlink"] is False
        assert storage["diagnostics"]["staging"]["exclusive_create"] is True
        assert any(
            "staging" in warning and "copy" in warning
            for warning in storage["warnings"]
        )
        payload = content.ascii_stl()
        uploaded = await api.post(
            "/api/v1/ingest/model",
            headers=headers,
            files={"file": ("unraid.stl", payload, "model/stl")},
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])
        assert job["state"] == "completed", job
        downloaded = await api.get(
            f"/api/v1/files/{job['file_id']}/download", headers=headers
        )
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.content == payload


@pytest_asyncio.fixture(
    params=[
        pytest.param("vault", id="local-vault"),
        pytest.param("mounted", id="mounted-source"),
        pytest.param("s3", id="s3-vault", marks=pytest.mark.s3),
    ]
)
async def refused_original(api, tmp_path, request, e2e_db):
    from app.db.models import File
    from app.modules.storage.storage_backend.runtime import bind_backend
    from tests.e2e._jobs import completed_job
    from tests.fakes.s3_delivery import browser_s3

    headers = await _setup_and_login(api, tmp_path)
    original = b"invalid 3mf package"
    ca_file = None
    with ExitStack() as stack:
        if request.param == "s3":
            backend, tls = stack.enter_context(
                browser_s3(tmp_path, origin="http://app")
            )
            backend.ensure_setup()
            bind_backend(backend)
            ca_file = tls.ca_file
        if request.param == "mounted":
            root = tmp_path / "mounted"
            root.mkdir()
            (root / "broken.3mf").write_bytes(original)
            enabled = await api.put(
                "/api/v1/config",
                headers=headers,
                json={"external_libraries_enabled": True},
            )
            assert enabled.status_code == 200, enabled.text
            library = await api.post(
                "/api/v1/libraries",
                headers=headers,
                json={"name": "Refused mounted mesh", "root_path": str(root)},
            )
            assert library.status_code == 201, library.text
            await completed_job(
                api,
                await api.post(
                    f"/api/v1/libraries/{library.json()['id']}/scan", headers=headers
                ),
                headers,
            )
            e2e_db.expire_all()
            file_id = (
                e2e_db.exec(
                    select(File).where(File.external_library_id == library.json()["id"])
                )
                .one()
                .id
            )
        else:
            uploaded = await api.post(
                "/api/v1/ingest/model",
                files={"file": ("broken.3mf", original, "model/3mf")},
                data={"model_name": "Refused original"},
                headers=headers,
            )
            job = await completed_job(api, uploaded, headers)
            file_id = job["file_id"]
        if request.param == "s3":
            artifact = e2e_db.get(File, file_id)
            assert not artifact.is_external
            assert backend.read_bytes(artifact.path) == original
        listed = await api.get(f"/api/v1/files/{file_id}/derivatives", headers=headers)
        assert listed.status_code == 200, listed.text
        metadata = next(row for row in listed.json() if row["kind"] == "metadata")
        assert (metadata["state"], metadata["failure_reason"]) == (
            "failed",
            "invalid_source",
        )
        yield file_id, headers, original, ca_file


async def _original_response_bytes(response, ca_file):
    if ca_file is None:
        assert response.status_code == 200, response.text
        return response.content
    assert response.status_code == 307, response.text
    async with httpx.AsyncClient(
        verify=ssl.create_default_context(cafile=str(ca_file))
    ) as remote:
        downloaded = await remote.get(response.headers["location"])
    assert downloaded.status_code == 200, downloaded.text
    return downloaded.content


class TestMeshFailureRecovery:
    @pytest.mark.asyncio
    async def test_original_download_survives_viewer_failure(
        self, api, refused_original
    ):
        file_id, headers, original, ca_file = refused_original
        accepted = await api.get(f"/api/v1/files/{file_id}/stl", headers=headers)
        assert accepted.status_code == 202, accepted.text
        settle()
        failed = await api.get(f"/api/v1/files/{file_id}/stl", headers=headers)
        assert (failed.status_code, failed.json()["detail"]) == (422, "invalid_source")

        response = await api.get(f"/api/v1/files/{file_id}/download", headers=headers)
        downloaded = await _original_response_bytes(response, ca_file)

        assert downloaded == original

    @pytest.mark.asyncio
    async def test_signed_slicer_download_survives_viewer_failure(
        self, api, refused_original
    ):
        file_id, headers, original, _ca_file = refused_original
        await api.get(f"/api/v1/files/{file_id}/stl", headers=headers)
        settle()
        failed = await api.get(f"/api/v1/files/{file_id}/stl", headers=headers)
        assert (failed.status_code, failed.json()["detail"]) == (422, "invalid_source")
        signed = await api.get(f"/api/v1/files/{file_id}/slicer-url", headers=headers)

        response = await api.get(signed.json()["url"])

        assert response.status_code == 200, response.text
        assert response.content == original

    @pytest.mark.asyncio
    async def test_unchanged_terminal_failure_survives_reconciler_nudges(
        self, api, tmp_path, e2e_db, monkeypatch
    ):
        from app.db.models import DerivativeKind
        from app.modules.derivatives import kinds

        monkeypatch.setitem(_overlay, "mesh_max_render_triangles", 100)
        monkeypatch.setitem(_overlay, "mesh_memory_budget_fraction", 0)
        preview = io.BytesIO()
        Image.new("RGB", (32, 32), "red").save(preview, format="PNG")
        data = three_mf(
            build=tuple((1, None) for _ in range(2049)),
            extras={"Metadata/thumbnail.png": preview.getvalue()},
        )
        headers = await _setup_and_login(api, tmp_path)
        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("refused.3mf", data, "model/3mf")},
            data={"model_name": "Refused geometry"},
            headers=headers,
        )
        job = await _await_job(api, headers, uploaded.json()["job_id"])
        file_id = job["file_id"]
        before = e2e_db.exec(
            select(ArtifactDerivative).where(
                ArtifactDerivative.file_id == file_id,
                ArtifactDerivative.kind == DerivativeKind.METADATA,
            )
        ).one()
        updated, attempts = before.updated_at, before.attempts
        assert before.state == "failed"
        assert before.failure_reason == "resource_limit"
        assert before.next_attempt_at is None
        assert attempts == settings.derivative_max_attempts
        assert before.recipe_version == kinds.THREE_MF_GEOMETRY_RECIPE
        thumbnail = await _thumbnail_derivative(api, headers, file_id)
        assert thumbnail["state"] == "ready"
        assert thumbnail["recipe_version"] == kinds.THREE_MF_THUMBNAIL_RECIPE
        assert _thumbnail_output(e2e_db, file_id)["strategy"] == "embedded"
        image_response = await api.get(
            f"/api/v1/files/{file_id}/thumbnail", headers=headers
        )
        assert image_response.status_code == 200, image_response.text
        for _ in range(3):
            response = await api.post(
                "/api/v1/admin/work/derivatives/metadata/regenerate",
                headers=headers,
                json={"mode": "missing"},
            )
            assert response.status_code == 202
            settle()
        e2e_db.expire_all()
        after = e2e_db.get(ArtifactDerivative, before.id)
        assert after.updated_at == updated
        assert after.attempts == attempts
        assert after.state == "failed"
        assert after.failure_reason == "resource_limit"
        assert after.next_attempt_at is None
        assert after.recipe_version == kinds.THREE_MF_GEOMETRY_RECIPE
        original = await api.get(f"/api/v1/files/{file_id}/download", headers=headers)
        assert original.status_code == 200, original.text
        assert original.content == data
        with zipfile.ZipFile(io.BytesIO(original.content)) as archive:
            assert archive.read("Metadata/thumbnail.png") == preview.getvalue()
        still_ready = await api.get(
            f"/api/v1/files/{file_id}/thumbnail", headers=headers
        )
        assert still_ready.status_code == 200, still_ready.text
        assert still_ready.content == image_response.content

    @pytest.mark.asyncio
    async def test_original_download_survives_geometry_failure(
        self, api, refused_original
    ):
        import hashlib

        file_id, headers, original, ca_file = refused_original
        response = await api.get(
            f"/api/v1/files/{file_id}/download",
            headers={**headers, "Sec-Fetch-Mode": "cors", "Origin": "http://app"},
        )
        downloaded = await _original_response_bytes(response, ca_file)
        assert hashlib.sha256(downloaded).digest() == hashlib.sha256(original).digest()

    @pytest.mark.asyncio
    async def test_signed_slicer_download_survives_geometry_failure(
        self, api, refused_original
    ):
        import hashlib

        file_id, headers, original, _ca_file = refused_original
        signed = await api.get(f"/api/v1/files/{file_id}/slicer-url", headers=headers)
        assert signed.status_code == 200, signed.text
        response = await api.get(signed.json()["url"])
        assert response.status_code == 200, response.text
        downloaded = response.content
        assert hashlib.sha256(downloaded).digest() == hashlib.sha256(original).digest()

    @pytest.mark.asyncio
    async def test_healthy_artifact_finishes_after_a_bad_file(self, api, tmp_path):
        from tests.factories.content import binary_stl

        headers = await _setup_and_login(api, tmp_path)
        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("broken.3mf", b"invalid package", "model/3mf")},
            data={"model_name": "Broken first"},
            headers=headers,
        )
        await _await_job(api, headers, uploaded.json()["job_id"])
        healthy = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("healthy.stl", binary_stl(), "model/stl")},
            data={"model_name": "Healthy next"},
            headers=headers,
        )
        job = await _await_job(api, headers, healthy.json()["job_id"])
        assert job["state"] == "completed"
        derivatives = (
            await api.get(
                f"/api/v1/files/{job['file_id']}/derivatives", headers=headers
            )
        ).json()
        assert (
            next(row for row in derivatives if row["kind"] == "metadata")["state"]
            == "ready"
        )


class TestStagedMeshOutputs:
    @pytest.mark.asyncio
    async def test_basic_outputs_are_available_before_fingerprint_finishes(
        self,
        api,
        tmp_path,
        e2e_db,
        monkeypatch,
    ):
        import asyncio
        import os
        import threading
        import time

        from app.db.session import get_session_factory, override_session_factory
        from app.modules.media import mesh_isolation

        headers = await _setup_and_login(api, tmp_path)
        configured = await api.patch(
            "/api/v1/similarity/settings",
            headers=headers,
            json={"enabled": True, "fingerprint_on_ingest": True},
        )
        assert configured.status_code == 200, configured.text
        started = tmp_path / "fingerprint-started"
        release = tmp_path / "fingerprint-release"
        worker = tmp_path / "gated_mesh_worker.py"
        worker.write_text(
            "import json,sys,time\n"
            "from pathlib import Path\n"
            "from app.core.native_settings import install\n"
            'install(json.loads(sys.argv[1])["native_settings"])\n'
            "from app.modules.media import thumbnail_engine,mesh_worker\n"
            f"started=Path({str(started)!r}); release=Path({str(release)!r})\n"
            "extract=thumbnail_engine.extract\n"
            "def gated(prepared):\n"
            "    started.write_text('started')\n"
            "    deadline=time.monotonic()+15\n"
            "    while not release.exists():\n"
            "        if time.monotonic()>deadline: raise RuntimeError('test gate deadline')\n"
            "        time.sleep(0.01)\n"
            "    return extract(prepared)\n"
            "thumbnail_engine.extract=gated\n"
            "raise SystemExit(mesh_worker.main(sys.argv[1:]))\n"
        )
        monkeypatch.setenv("PYTHONPATH", str(tmp_path), prepend=os.pathsep)
        launch = mesh_isolation.worker_command

        def gated_command(module, argv, budget):
            if module == "app.modules.media.mesh_worker":
                return launch("gated_mesh_worker", argv, budget)
            return launch(module, argv, budget)

        monkeypatch.setattr(mesh_isolation, "worker_command", gated_command)
        payload = three_mf()
        response = await api.post(
            "/api/v1/ingest/model",
            headers=headers,
            files={"file": ("early.3mf", payload, "application/octet-stream")},
            data={"model_name": "Early mesh outputs"},
        )
        assert response.status_code == 202, response.text
        sessions = get_session_factory()
        failures = []

        def drain():
            # A factory crosses this boundary; each operation opens its own Session.
            override_session_factory(sessions)
            try:
                settle()
            except BaseException as exc:
                failures.append(exc)

        thread = threading.Thread(target=drain, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 12
            while not started.exists() and not failures and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert started.exists(), failures
            job = await api.get(
                f"/api/v1/jobs/{response.json()['job_id']}", headers=headers
            )
            assert job.status_code == 200, job.text
            file_id = job.json()["file_id"]
            publication_deadline = time.monotonic() + 5
            while True:
                assert thread.is_alive() and not release.exists()
                derivatives = await api.get(
                    f"/api/v1/files/{file_id}/derivatives", headers=headers
                )
                assert derivatives.status_code == 200, derivatives.text
                states = {row["kind"]: row["state"] for row in derivatives.json()}
                if states["metadata"] == states["thumbnail"] == "ready":
                    break
                assert time.monotonic() < publication_deadline, states
                await asyncio.sleep(0.02)
            assert states["metadata"] == states["thumbnail"] == "ready"
            model = await api.get(
                f"/api/v1/models/{job.json()['model_id']}", headers=headers
            )
            assert model.status_code == 200, model.text
            assert any(file["id"] == file_id for file in model.json()["files"])
            image = await api.get(f"/api/v1/files/{file_id}/thumbnail", headers=headers)
            assert image.status_code == 200 and image.content
            original = await api.get(
                f"/api/v1/files/{file_id}/download", headers=headers
            )
            assert original.status_code == 200 and original.content == payload
            e2e_db.expire_all()
            assert (
                e2e_db.exec(
                    select(GeometryFingerprint).where(
                        GeometryFingerprint.file_id == file_id
                    )
                ).all()
                == []
            )
            assert thread.is_alive() and not release.exists()
        finally:
            release.touch()
            thread.join(timeout=20)
        assert not thread.is_alive(), "gated child did not finish/reap"
        assert failures == []
        e2e_db.expire_all()
        fingerprints = e2e_db.exec(
            select(GeometryFingerprint).where(GeometryFingerprint.file_id == file_id)
        ).all()
        assert fingerprints and all(row.state == "ready" for row in fingerprints)


class TestComputePlacement:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "mode,policy",
        [("cpu", "qualified"), ("auto", "qualified"), ("auto", "preview")],
        ids=["cpu", "automatic", "preview-without-runtime"],
    )
    async def test_publishes_mesh_outputs_without_gpu_qualification(
        self, api, tmp_path, monkeypatch, mode, policy
    ):
        monkeypatch.setitem(_overlay, "compute_mode", mode)
        monkeypatch.setitem(_overlay, "compute_render_policy", policy)
        headers = await _setup_and_login(api, tmp_path)
        payload = trimesh.creation.box(extents=(10, 20, 30)).export(file_type="stl")

        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("compute-box.stl", payload, "application/sla")},
            data={"model_name": "Compute placement"},
            headers=headers,
        )
        assert uploaded.status_code == 202, uploaded.text
        job = await _await_job(api, headers, uploaded.json()["job_id"])
        file_id = job["file_id"]
        thumbnail = await _thumbnail_derivative(api, headers, file_id)
        original = await api.get(f"/api/v1/files/{file_id}/download", headers=headers)

        assert thumbnail["state"] == "ready"
        assert original.content == payload
        listed = await api.get(f"/api/v1/files/{file_id}/derivatives", headers=headers)
        metadata = next(row for row in listed.json() if row["kind"] == "metadata")
        assert metadata["state"] == "ready"


class TestBurstMeshCovers:
    @pytest.mark.asyncio
    async def test_publishes_covers_for_a_cpu_only_burst(
        self, api, tmp_path, monkeypatch
    ):
        monkeypatch.setitem(_overlay, "compute_mode", "cpu")
        headers = await _setup_and_login(api, tmp_path)
        jobs = []
        for size in (1, 2, 3, 4):
            mesh = tetrahedron()
            mesh.apply_scale(size)
            source = mesh.export(file_type="stl")
            response = await api.post(
                "/api/v1/ingest/model",
                files={"file": (f"burst-{size}.stl", source, "application/sla")},
                headers=headers,
            )
            assert response.status_code == 202, response.text
            jobs.append(response.json()["job_id"])

        settle()

        for job_id in jobs:
            completed = await api.get(f"/api/v1/jobs/{job_id}", headers=headers)
            assert completed.json()["state"] == "completed", completed.text
            thumbnail = await api.get(
                f"/api/v1/files/{completed.json()['file_id']}/thumbnail",
                headers=headers,
            )
            assert thumbnail.status_code == 200, thumbnail.text
            assert thumbnail.headers["content-type"] == "image/webp"
