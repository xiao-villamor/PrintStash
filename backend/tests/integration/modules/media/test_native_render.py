"""Real thumbnail entries route CPU covers through the native kernels or NumPy.

Each case runs twice: with ``printstash_native`` built from ``backend/rust``
and importable by the workers, and without it. Covers must be the same bytes;
the reported backend must say which one rendered them.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest
import trimesh

from app.modules.media import mesh_isolation, mesh_render, native_render, worker_launch
from app.modules.media.mesh_contracts import ThumbnailRequest
from app.modules.media.mesh_telemetry import MeshPhase, NativeRenderState
from tests.factories import content
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
)
from tests.fixtures.native_extension import (
    without_native_extension as without_native_extension,
)
from tests.paths import BACKEND_DIR

BACKENDS = {
    "native": ("with_native_extension", NativeRenderState.NATIVE),
    "reference": ("without_native_extension", NativeRenderState.MISSING),
}


@pytest.fixture(params=sorted(BACKENDS))
def backend(request: pytest.FixtureRequest) -> NativeRenderState:
    fixture, state = BACKENDS[request.param]
    request.getfixturevalue(fixture)
    # A template started under the other import path must not serve this case.
    worker_launch.stop_template()
    request.addfinalizer(worker_launch.stop_template)
    return state


def _reference_cover(path: Path) -> bytes:
    """The cover from the Python reader and the NumPy rasteriser."""
    from app.modules.media import native_stl, visual_loading

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(native_stl, "ascii_blocks", lambda stream, limits, failure: None)
        patch.setattr(visual_loading, "read_preview", lambda source, limits: None)
        mesh = visual_loading.load_visual_mesh(path, path.suffix)
    cover = mesh_render._core.render_mesh_thumbnail(
        mesh,
        path.name,
        640,
        480,
        rasterise_triangles=mesh_render._core._rasterise_triangles,
        output_format="WEBP",
        supersample=mesh_render.studio_supersample(),
    )
    assert cover is not None
    return cover


def _renderer(result):
    (render,) = [stat for stat in result.phase_stats if stat.phase is MeshPhase.RENDER]
    assert render.renderer is not None
    return render.renderer


class TestForkedJobs:
    def test_each_job_reports_its_backend_without_repeating_the_check(
        self, tmp_path: Path, monkeypatch, backend: NativeRenderState
    ) -> None:
        launched: list[type] = []
        launch = mesh_isolation.worker_launch.launch

        def recorded(*args, **kwargs):
            worker = launch(*args, **kwargs)
            launched.append(type(worker))
            return worker

        monkeypatch.setattr(mesh_isolation.worker_launch, "launch", recorded)
        path = tmp_path / "cube.stl"
        path.write_bytes(content.binary_stl())
        request = ThumbnailRequest(
            path,
            file_type="stl",
            include_fingerprint=False,
            output_format="WEBP",
            reason="derivative",
        )

        results = [mesh_isolation.generate(request) for _ in range(3)]

        # Every job is forked: warming the kernels must not cost the template
        # the address-space headroom that lets it fork small jobs.
        assert launched == [mesh_isolation.worker_launch.ForkedWorker] * 3
        assert {result.image for result in results} == {_reference_cover(path)}
        for result in results:
            renderer = _renderer(result)
            assert renderer.state is backend
            if backend is NativeRenderState.NATIVE:
                assert renderer.raster_native > 0 and renderer.raster_reference == 0
                assert renderer.grid_native == 1
                assert renderer.shade_native_blocks > 0
                # The template obtained the verdict before forking this job.
                assert renderer.shader_checks == 0
                assert renderer.inherited_shader_hits > 0
                assert renderer.prior_shader_check_ns > 0
            else:
                assert renderer.raster_native == renderer.grid_native == 0


def _packet_spec(directory: Path) -> tuple[dict, str]:
    from printstash_core.mesh.preview_profile import preview_appearance

    from app.modules.media.thumbnail_packet import write_packet

    mesh = trimesh.creation.torus(4, 1, 64, 32)
    prepared = mesh_render.prepare_preview_packet(mesh)
    assert prepared is not None
    descriptor = write_packet(prepared, directory, 640, 480)
    owned = directory.stat()
    spec = {
        "preview_appearance": asdict(preview_appearance()),
        "overrides": {"compute_mode": "cpu"},
        "directory": str(directory),
        "directory_identity": [owned.st_dev, owned.st_ino],
        "packet": asdict(descriptor),
        "width": 640,
        "height": 480,
    }
    reference = mesh_render._core.render_prepared_thumbnail(
        mesh_render.canonical(prepared, cache=True, face_chunk_size=64_000),
        "thumbnail",
        width=640,
        height=480,
        rasterise_triangles=mesh_render._core._rasterise_triangles,
        output_format="WEBP",
        supersample=mesh_render.studio_supersample(),
    )
    assert reference is not None
    return spec, hashlib.sha256(reference).hexdigest()


class TestStagedCpuEntry:
    @pytest.mark.parametrize("offset", [1, 4], ids=["vertices", "faces"])
    def test_renders_unaligned_packet_arrays(self, offset, with_native_extension):
        from app.modules.media import compute_geometry

        prepared = mesh_render.prepare_mesh_render(trimesh.creation.box())
        assert prepared is not None
        payload = compute_geometry.encode(prepared, 128, 96, (None,), False)
        _, _, body = compute_geometry.split(payload)
        # A variable-length header can leave float32 vertices or only the
        # int64 faces unaligned even though all arrays are contiguous.
        packet = memoryview(bytes(offset) + body)[offset:]
        recovered = compute_geometry.decode_arrays(
            packet, compute_geometry.layout_for(prepared)
        )
        expected = mesh_render._core.render_prepared_thumbnail(
            prepared,
            "thumbnail",
            width=128,
            height=96,
            rasterise_triangles=mesh_render._core._rasterise_triangles,
            output_format="WEBP",
            supersample=mesh_render.studio_supersample(),
        )

        actual = mesh_render.render_prepared_thumbnail(
            recovered, "thumbnail", width=128, height=96, output_format="WEBP"
        )

        assert expected is not None
        assert actual == expected

    def test_routes_the_recovered_packet(
        self, tmp_path: Path, capfd, backend: NativeRenderState
    ) -> None:
        from app.modules.media import thumbnail_cpu_worker

        spec, _reference = _packet_spec(tmp_path)
        before = native_render.counters()

        assert thumbnail_cpu_worker.main([json.dumps(spec)]) == 0

        capfd.readouterr()  # the worker's WebP reply
        renderer = native_render.renderer_since(before)
        assert renderer is not None and renderer.state is backend
        assert (renderer.raster_native > 0) is (backend is NativeRenderState.NATIVE)

    def test_a_fresh_interpreter_renders_the_reference_bytes(
        self, tmp_path: Path, backend: NativeRenderState
    ) -> None:
        spec, reference = _packet_spec(tmp_path)
        reply = subprocess.run(
            [sys.executable, "-m", "app.modules.media.thumbnail_cpu_worker"]
            + [json.dumps(spec)],
            cwd=BACKEND_DIR,
            env={**os.environ},
            capture_output=True,
            timeout=120,
            check=True,
        )

        assert hashlib.sha256(reply.stdout).hexdigest() == reference


def _ascii_stl(path: Path) -> Path:
    import trimesh

    path.write_text(trimesh.creation.torus(4, 1, 48, 24).export(file_type="stl_ascii"))
    return path


class TestAsciiSource:
    def test_the_engine_reads_ascii_through_the_selected_reader(
        self, tmp_path: Path, backend: NativeRenderState
    ) -> None:
        from app.modules.media.thumbnail_engine import ThumbnailEngine

        path = _ascii_stl(tmp_path / "torus.stl")

        result = ThumbnailEngine().generate(
            ThumbnailRequest(path, file_type="stl", output_format="WEBP")
        )

        snapshot = native_render.stats()
        native = backend is NativeRenderState.NATIVE
        assert (snapshot["ascii_native_reads"], snapshot["ascii_reference_reads"]) == (
            (1, 0) if native else (0, 1)
        )
        assert result.image == _reference_cover(path)

    def test_a_forked_job_publishes_the_reference_cover(
        self, tmp_path: Path, backend: NativeRenderState
    ) -> None:
        path = _ascii_stl(tmp_path / "torus.stl")

        result = mesh_isolation.generate(
            ThumbnailRequest(
                path, file_type="stl", include_fingerprint=False, output_format="WEBP"
            )
        )

        assert result.image == _reference_cover(path)
        assert result.geometry["triangle_count"] == 48 * 24 * 2


class TestObjSource:
    def test_the_engine_reads_obj_previews_through_the_selected_reader(
        self, tmp_path: Path, backend: NativeRenderState
    ) -> None:
        from app.modules.media.thumbnail_engine import ThumbnailEngine

        path = tmp_path / "torus.obj"
        path.write_text(
            trimesh.creation.torus(4, 1, 48, 24).export(
                file_type="obj", include_normals=True
            )
        )

        result = ThumbnailEngine().generate(
            ThumbnailRequest(
                path, file_type="obj", include_geometry=False, output_format="WEBP"
            )
        )

        snapshot = native_render.stats()
        native = backend is NativeRenderState.NATIVE
        assert (snapshot["obj_native_reads"], snapshot["obj_reference_reads"]) == (
            (1, 0) if native else (0, 1)
        )
        assert result.image == _reference_cover(path)
