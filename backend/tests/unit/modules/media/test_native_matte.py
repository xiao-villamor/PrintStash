"""Fingerprint views retain the portable recipe down to every rendered pixel."""

from types import ModuleType
from unittest.mock import Mock

import numpy as np
import pytest
import trimesh
from printstash_core.mesh.rasterizer import render_prepared_pixels
from printstash_core.mesh.render_geometry import (
    FrozenRender,
    prepare_frozen_mesh_render,
)

from app.modules.media import fingerprints, native_render
from tests.factories.geometry import tetrahedron
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
)


def _render(prepared, rotation, *, depth=None, chunk=64_000):
    pixels = render_prepared_pixels(
        prepared,
        "geometry-descriptor",
        width=64,
        height=64,
        matte=True,
        view_rotation=rotation,
        face_chunk_size=chunk,
        matte_depth=depth,
    )
    assert pixels is not None
    return pixels.rgba


def _triangle(z):
    return [[0.0, 0.0, z], [0.0, 2.0, z], [2.0, 0.0, z]]


class TestPortableViews:
    @pytest.mark.parametrize("module", [None, ModuleType("printstash_native")])
    def test_keeps_portable_views_without_native_depth(self, module, monkeypatch):
        monkeypatch.setattr(native_render, "kernels", lambda: module)
        mesh = tetrahedron()

        assert fingerprints._matte_depth() is None
        values = fingerprints._describe(mesh.vertices, mesh.faces, partial=False)

        assert len(values["view_blob"]) == 48


@pytest.mark.usefixtures("with_native_extension")
class TestNativeViews:
    @pytest.mark.parametrize("chunk", [59, 64_000])
    def test_matches_matte_pixels_across_cameras_and_chunks(self, chunk):
        depth = fingerprints._matte_depth()
        assert depth is not None
        cameras = []
        for axis in range(3):
            for sign in (-1, 1):
                rotation = np.roll(np.eye(3), -axis, axis=0)
                rotation[[0, 2]] *= sign
                cameras.append(rotation)
        cameras.append(np.diag([-1.0, 1.0, 1.0]))
        for mesh in (tetrahedron(), trimesh.creation.icosphere(subdivisions=2)):
            prepared = prepare_frozen_mesh_render(mesh)
            assert prepared is not None
            for camera in cameras:
                expected = _render(prepared, camera, chunk=chunk)
                assert _render(prepared, camera, chunk=chunk, depth=depth) == expected

    def test_keeps_the_first_visible_face_at_equal_depth(self):
        depth = fingerprints._matte_depth()
        assert depth is not None
        view = np.array([_triangle(z) for z in [4.0, 1.0, 1.0, 3.0]], np.float32)

        hits = depth(view, view, 1.0, 2, 2)

        assert hits.front_count == 4
        np.testing.assert_array_equal(hits.pixels, [0, 1, 2])
        np.testing.assert_array_equal(hits.faces, [1, 1, 1])
        np.testing.assert_array_equal(hits.depths, np.ones(3))
        np.testing.assert_array_equal(
            hits.weights, [[0.5, 0.25, 0.25], [0, 0.25, 0.75], [0, 0.75, 0.25]]
        )

    def test_distinguishes_uncovered_faces_from_a_back_facing_view(self):
        depth = fingerprints._matte_depth()
        assert depth is not None
        tiny = np.array([_triangle(0)], np.float32) * 0.01
        back = np.ascontiguousarray(tiny[:, ::-1])

        assert depth(tiny, tiny, 1.0, 2, 2).front_count == 1
        assert depth(tiny, tiny, 1.0, 2, 2).pixels.size == 0
        assert depth(back, back, 1.0, 2, 2).front_count == 0
        assert depth(back, back, -1.0, 2, 2).front_count == 1
        zeros = np.zeros_like(back)
        assert depth(zeros, zeros, 1.0, 2, 2).front_count == 0

        # A visible sliver must suppress the silhouette of the large back face.
        vertices = np.vstack([np.array(_triangle(0))[::-1], [1, 1, 0] + tiny[0] * 0.05])
        for faces in ([[0, 1, 2]], [[0, 1, 2], [3, 4, 5]]):
            mesh = trimesh.Trimesh(vertices, faces, process=False)
            prepared = prepare_frozen_mesh_render(mesh)
            assert prepared is not None
            expected = _render(prepared, np.eye(3), chunk=1)
            assert _render(prepared, np.eye(3), chunk=1, depth=depth) == expected
            assert bool(any(expected[3::4])) == (len(faces) == 1)

    def test_shades_only_faces_that_win_a_pixel(self, monkeypatch):
        depth = fingerprints._matte_depth()
        assert depth is not None
        mesh = trimesh.Trimesh(
            np.vstack([_triangle(z) for z in range(20)]),
            np.arange(60).reshape(-1, 3),
            process=False,
        )
        prepared = prepare_frozen_mesh_render(mesh)
        assert prepared is not None
        expected = _render(prepared, np.eye(3), chunk=5)
        seen = []
        original = FrozenRender.normals_for

        def record(self, faces):
            seen.extend(faces.tolist())
            return original(self, faces)

        monkeypatch.setattr(FrozenRender, "normals_for", record)

        assert _render(prepared, np.eye(3), chunk=5, depth=depth) == expected
        assert seen == [[0, 1, 2]]

    def test_computes_every_descriptor_view_with_native_depth(self, monkeypatch):
        module = native_render.kernels()
        assert module is not None
        mesh = tetrahedron()
        with monkeypatch.context() as context:
            context.setattr(native_render, "kernels", lambda: None)
            expected = fingerprints._describe(mesh.vertices, mesh.faces, partial=False)
        compute = Mock(wraps=module.matte_depth)
        monkeypatch.setattr(module, "matte_depth", compute)

        actual = fingerprints._describe(mesh.vertices, mesh.faces, partial=False)

        assert compute.call_count == 6
        assert actual == expected

    @pytest.mark.parametrize(
        "fault",
        ["shape", "layout", "empty", "large", "nan", "camera", "width", "height"],
    )
    def test_rejects_invalid_matte_buffers(self, fault):
        module = native_render.kernels()
        assert module is not None
        n = {"large": 64_001, "empty": 0}.get(fault, 1)
        view = np.zeros((n, 3, 3), dtype=np.float32)
        screen = view.copy()
        if fault == "shape":
            screen = screen[0]
        if fault == "layout":
            screen = screen[:, ::-1]
        if fault == "nan":
            view[0, 0, 0] = np.nan
        handedness = 0.0 if fault == "camera" else 1.0
        width = 0 if fault == "width" else 128
        height = 100_000 if fault == "height" else 128

        with pytest.raises(ValueError, match="invalid_matte_depth"):
            module.matte_depth(view, screen, handedness, width, height)
