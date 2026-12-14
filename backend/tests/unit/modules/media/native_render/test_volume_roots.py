"""Indexed 3MF resources retain their original winding and component origins."""

import sys
from types import ModuleType
from unittest.mock import Mock

import numpy as np
import pytest
import trimesh
from printstash_core.mesh.similarity.components import (
    ExpandedScene,
    Instance,
    MeshResource,
)

from app.modules.media import native_render
from app.modules.media.scene_measurements import measure_scene
from tests.factories.geometry import tetrahedron
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
)


def _scene(vertices, faces):
    return ExpandedScene(
        (MeshResource("part", vertices, faces),), (Instance("part", np.eye(4)),)
    )


@pytest.mark.parametrize("module", [None, ModuleType("printstash_native")])
def test_an_older_extension_can_still_measure_components(monkeypatch, module):
    monkeypatch.setattr(native_render, "kernels", lambda: module)
    mesh = tetrahedron()
    measured = measure_scene(_scene(np.asarray(mesh.vertices), np.asarray(mesh.faces)))

    assert measured.geometry["volume_mm3"] == 1000.0


@pytest.mark.usefixtures("with_native_extension")
class TestNativeVolumeRoots:
    def test_closed_resource_skips_the_portable_mesh(self, monkeypatch):
        mesh = tetrahedron()
        scene = _scene(np.asarray(mesh.vertices), np.asarray(mesh.faces))
        monkeypatch.setitem(sys.modules, "trimesh", None)

        assert measure_scene(scene).geometry["volume_mm3"] == 1000.0

    def test_interleaved_shells_keep_their_own_first_face(self, monkeypatch):
        module = native_render.kernels()
        assert module is not None
        mesh = tetrahedron()
        vertices = np.vstack((mesh.vertices, mesh.vertices + [1e10, -1e8, 0]))
        faces = np.vstack((mesh.faces, mesh.faces + 4))[[5, 3, 0, 7, 2, 4, 6, 1]]
        scene = _scene(vertices, faces)
        before = vertices.tobytes(), faces.tobytes()
        with monkeypatch.context() as portable:
            portable.setattr(native_render, "kernels", lambda: None)
            expected = measure_scene(scene)

        # The closed, oriented result already proved the edge pairs. Materializing
        # all Trimesh edges or building its adjacency a second time is redundant.
        def unexpected(*_args, **_kwargs):
            raise AssertionError("repeated topology discovery")

        monkeypatch.setattr(trimesh.Trimesh, "is_watertight", property(unexpected))
        monkeypatch.setattr(trimesh.Trimesh, "face_adjacency", property(unexpected))
        assert measure_scene(scene) == expected
        assert expected.geometry["volume_mm3"] == 2000.0
        assert (vertices.tobytes(), faces.tobytes()) == before
        roots = module.indexed_volume_roots(faces, len(vertices))
        assert np.frombuffer(roots, np.int64).tolist() == [0, 1, 1, 0, 1, 0, 0, 1]

    def test_keeps_the_portable_verdict_for_unresolved_topology(self, monkeypatch):
        module = native_render.kernels()
        assert module is not None
        mesh = tetrahedron()
        vertices = np.asarray(mesh.vertices)
        faces = np.asarray(mesh.faces)
        reverse = faces.copy()
        reverse[1] = reverse[1, ::-1]
        compute = Mock(wraps=module.indexed_volume_roots)
        monkeypatch.setattr(module, "indexed_volume_roots", compute)

        for corners in (reverse, faces[1:], np.vstack((faces, faces))):
            scene = _scene(vertices, corners)
            with monkeypatch.context() as portable:
                portable.setattr(native_render, "kernels", lambda: None)
                expected = measure_scene(scene)
            assert measure_scene(scene) == expected
            assert module.indexed_volume_roots(corners, len(vertices)) is None
        assert compute.call_count == 6

    def test_checks_native_input_before_allocating_an_edge_table(self):
        module = native_render.kernels()
        assert module is not None
        compute = module.indexed_volume_roots
        faces = np.array([[0, 1, 2], [0, 2, 3]], dtype=np.int64)
        for indices, vertices in (
            (faces[:0], 4),
            (faces.ravel(), 4),
            (faces.T.copy(), 4),
            (faces[::-1], 4),
            (np.empty((2_000_001, 3), np.int64), 4),
            (faces, 0),
            (faces, 6_000_001),
            (faces, 3),
            (faces - 1, 4),
            (faces + 2**32, 4),
        ):
            with pytest.raises(ValueError, match="invalid_indexed"):
                compute(indices, vertices)
        with pytest.raises(BufferError):
            compute(faces.astype(np.float64), 4)

    @pytest.mark.parametrize("count", [1, 23, 4096])
    def test_centered_terms_match_numpy_before_reduction(self, count):
        module = native_render.kernels()
        assert module is not None
        rng = np.random.default_rng(814625)
        points = rng.normal(size=(100, 3)) * [1e-14, 1e6, 1e2]
        faces = rng.integers(0, len(points), size=(count, 3), dtype=np.int64)
        origins = rng.integers(0, len(points), size=count, dtype=np.int64)
        points.flags.writeable = False
        faces.flags.writeable = False
        origins.flags.writeable = False
        a, b, c = np.moveaxis(points[faces] - points[origins, None, :], 1, 0)
        expected = np.cross(b - a, c - b)[:, 0] * (a[:, 0] + b[:, 0] + c[:, 0])

        assert module.volume_terms(points, faces, origins) == expected.tobytes()

    def test_volume_terms_reject_invalid_buffers_before_each_gather(self):
        module = native_render.kernels()
        assert module is not None
        points = np.eye(3, dtype=np.float64)
        faces = np.array([[0, 1, 2], [0, 2, 1]], dtype=np.int64)
        origins = np.array([0, 1], dtype=np.int64)
        for vertices, indices, first in (
            (points[::-1], faces, origins),
            (points.ravel(), faces, origins),
            (points, faces[::-1], origins),
            (points, faces, origins[::-1]),
            (points, faces, origins[:1]),
            (points, faces, origins + len(points) - 1),
            (points, faces - 1, origins),
            (points, faces + 1, origins),
            (points, faces, origins - 1),
            (points, faces + 2**32, origins),
            (points, faces, origins + 2**32),
            (points, np.zeros((4097, 3), np.int64), np.zeros(4097, np.int64)),
        ):
            with pytest.raises(ValueError, match="invalid_volume_batch"):
                module.volume_terms(vertices, indices, first)
        with pytest.raises(BufferError):
            module.volume_terms(points.astype(np.float32), faces, origins)
