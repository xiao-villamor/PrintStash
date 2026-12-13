"""Rendering keeps ordered float32 crease weights and whole position groups."""

from types import SimpleNamespace

import numpy as np
import pytest
import trimesh
from printstash_core.mesh import render_geometry as geometry

from app.modules.media import native_render
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
)


class TestPortableCreases:
    @pytest.mark.parametrize("reason", ["missing", "incompatible", "strided"])
    def test_keeps_portable_creases_for_unsupported_inputs(self, reason, monkeypatch):
        module = SimpleNamespace(
            crease_normals=lambda *_: pytest.fail("unexpected native call"),
            MAX_CREASE_DEGREE=32,
        )
        if reason == "missing":
            del module.crease_normals
        monkeypatch.setattr(native_render, "kernels", lambda: module)
        monkeypatch.setattr(
            native_render, "_ordered_crease_sums", lambda _: reason != "incompatible"
        )
        normals = np.eye(3, dtype=np.float32)
        angles = np.ones(9, np.float32)
        positions = np.arange(9, dtype=np.int32)
        if reason == "strided":
            angles = angles[::-1]

        with geometry.normal_kernels(native_render):
            result = geometry._crease_normals(normals, angles, positions, 9)

        np.testing.assert_array_equal(result, np.repeat(normals[:, None], 3, axis=1))

    def test_detects_an_incompatible_reduction_order(self, monkeypatch):
        # Exercise the check without updating the cached process verdict.
        reference = np.cumsum

        def reordered(values, *args, **kwargs):
            return reference(values, *args, **kwargs) + 1

        monkeypatch.setattr(np, "cumsum", reordered)
        assert not native_render._ordered_crease_sums.__wrapped__(32)


@pytest.mark.usefixtures("with_native_extension")
class TestNativeCreases:
    @pytest.mark.parametrize(
        "mesh",
        [trimesh.creation.icosphere(subdivisions=3), trimesh.creation.box()],
        ids=["smooth", "sharp"],
    )
    def test_preserves_the_studio_crease_normals(self, mesh, monkeypatch):
        module = native_render.kernels()
        assert module is not None
        compute = module.crease_normals
        calls = []

        def capture(*args):
            result = compute(*args)
            calls.append(len(result[1]))
            return result

        monkeypatch.setattr(module, "crease_normals", capture)
        expected = geometry.prepare_mesh_render(mesh)
        with geometry.normal_kernels(native_render):
            actual = geometry.prepare_mesh_render(mesh)

        assert expected is not None and actual is not None
        assert actual.corner_normals.tobytes() == expected.corner_normals.tobytes()
        assert not actual.corner_normals.flags.writeable
        assert calls == (
            [0] if native_render._ordered_crease_sums(module.MAX_CREASE_DEGREE) else []
        )

    def test_defers_whole_fans_in_input_order(self):
        module = native_render.kernels()
        assert module is not None
        n = module.MAX_CREASE_DEGREE + 1
        face_normals = np.tile([1, 0, 0], (n, 1)).astype(np.float32)
        face_normals[1] = [geometry._CREASE_COSINE, 0.5, 0]
        face_normals[2] = [geometry._COPLANAR_COSINE, 0.0014142, 0]
        angles = np.linspace(0.1, 1.0, n * 3, dtype=np.float32)
        positions = np.arange(n * 3, dtype=np.int32)
        positions[::3] = 0
        positions[4], positions[8] = 1, 2
        args = face_normals, angles, positions, len(positions)
        expected = geometry._crease_normals(*args)

        _, pending = module.crease_normals(
            *args, geometry._CREASE_COSINE, geometry._COPLANAR_COSINE
        )

        assert np.frombuffer(pending, np.uint32).tolist() == [
            *range(0, 3 * n, 3),
            1,
            4,
            2,
            8,
        ]
        with geometry.normal_kernels(native_render):
            actual = geometry._crease_normals(*args)
        assert actual.tobytes() == expected.tobytes()

    @pytest.mark.parametrize(
        "reason",
        ["layout", "size", "index", "negative", "angle", "normal", "threshold"],
    )
    def test_refuses_invalid_crease_buffers(self, reason):
        module = native_render.kernels()
        assert module is not None
        normals = np.eye(3, dtype=np.float32)
        angles = np.ones(9, np.float32)
        ids = np.arange(9, dtype=np.int32)
        if reason == "layout":
            normals = normals[::-1]
        if reason == "size":
            ids = ids[:-1]
        if reason == "index":
            ids[0] = 9
        if reason == "negative":
            ids[0] = -1
        if reason == "angle":
            angles[0] = np.inf
        if reason == "normal":
            normals[0, 0] = np.nan
        crease = 1.0 if reason == "threshold" else geometry._CREASE_COSINE
        with pytest.raises(ValueError, match="invalid_crease_normals"):
            module.crease_normals(
                normals, angles, ids, 9, crease, geometry._COPLANAR_COSINE
            )
