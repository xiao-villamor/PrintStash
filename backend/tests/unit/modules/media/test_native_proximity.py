"""Cloud ranking and surface verification must agree with the portable indexes."""

from __future__ import annotations

import numpy as np
import pytest
from printstash_core.mesh.similarity import GeometryError, cloud
from printstash_core.mesh.similarity.geometry import prepare_surface
from printstash_core.mesh.similarity.proximity import SurfaceProximity
from printstash_core.mesh.similarity.verification import verify_meshes

from app.modules.media import native_proximity, native_render
from tests.factories.geometry import tetrahedron
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
)
from tests.fixtures.native_extension import (
    without_native_extension as without_native_extension,
)


class TestIndexFactory:
    @pytest.mark.usefixtures("without_native_extension")
    def test_keeps_cloud_alignment_portable_without_the_module(self):
        assert native_proximity.cloud_index_factory() is None

    @pytest.mark.usefixtures("with_native_extension")
    def test_keeps_cloud_alignment_portable_with_an_old_module(self, monkeypatch):
        module = native_render.kernels()
        assert module is not None
        monkeypatch.delattr(module, "CloudIndex")

        assert native_proximity.cloud_index_factory() is None

    @pytest.mark.usefixtures("with_native_extension")
    def test_declines_a_different_cloud_distance_reduction(self, monkeypatch):
        module = native_render.kernels()
        assert module is not None
        original = module.CloudIndex

        class Incompatible:
            def __init__(self, target):
                self.index = original(target)

            def query(self, samples):
                distances, ids = self.index.query(samples)
                wrong = np.nextafter(np.frombuffer(distances), np.inf)
                return wrong.tobytes(), ids

        monkeypatch.setattr(module, "CloudIndex", Incompatible)

        assert native_proximity.cloud_index_factory() is None

    @pytest.mark.usefixtures("without_native_extension")
    def test_keeps_the_portable_index_without_an_extension(self):
        assert native_proximity.index_factory() is None

    @pytest.mark.usefixtures("with_native_extension")
    def test_keeps_the_portable_index_for_older_kernels(self, monkeypatch):
        module = native_render.kernels()
        assert module is not None
        monkeypatch.delattr(module, "SurfaceIndex")

        assert native_proximity.index_factory() is None

    @pytest.mark.usefixtures("with_native_extension")
    def test_declines_a_different_projection_reduction(self, monkeypatch):
        original = np.einsum

        def incompatible(expression, *arrays):
            if expression == "pti,ti->pt":
                return np.zeros((1, 1))
            return original(expression, *arrays)

        monkeypatch.setattr(np, "einsum", incompatible)

        assert native_proximity.index_factory() is None

    @pytest.mark.usefixtures("with_native_extension")
    def test_keeps_the_portable_index_for_a_different_reduction(self, monkeypatch):
        monkeypatch.setattr(np, "einsum", lambda *args: np.zeros(1))

        assert native_proximity.index_factory() is None


@pytest.mark.usefixtures("with_native_extension")
class TestNativeIndex:
    @pytest.mark.parametrize("count", [1, 32, 33, 257], ids=str)
    def test_preserves_closest_points(self, count):
        rng = np.random.default_rng(42)
        surface = prepare_surface(
            rng.normal(size=(3 * count, 3)), np.arange(3 * count).reshape(-1, 3)
        )
        points = rng.normal(size=(270, 3))[::2]
        factory = native_proximity.index_factory()
        assert factory is not None
        reference = SurfaceProximity(surface).closest(points)

        result = SurfaceProximity(surface, index_factory=factory).closest(points)

        np.testing.assert_array_equal(result[0], reference[0])
        np.testing.assert_array_equal(result[1], reference[1])

    def test_preserves_iterative_alignment_evidence(self):
        mesh = tetrahedron().subdivide().subdivide()
        other = mesh.copy()
        other.vertices[0] += [0.05, 0.02, -0.01]
        inputs = mesh.vertices, mesh.faces, other.vertices, other.faces
        factory = native_proximity.index_factory()
        assert factory is not None
        reference = verify_meshes(*inputs, sample_points=256)

        result = verify_meshes(*inputs, sample_points=256, proximity_index=factory)

        assert result == reference

    def test_keeps_first_equidistant_leaf_at_the_exact_work_limit(self):
        # The seed chooses the left leaf. Both leaves then contribute to the
        # proof, for 16 + 16 + 17 triangles in total.
        face = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]])
        low = np.tile(face - [0, 0, 1], (16, 1, 1))
        high = np.tile(face + [0, 0, 1], (17, 1, 1))
        factory = native_proximity.index_factory()
        assert factory is not None
        index = factory(np.concatenate((high, low)), None)

        _, nearest = index.closest(np.array([[0.25, 0.25, 0.0]]), 49, None)

        np.testing.assert_array_equal(nearest, [[0.25, 0.25, -1.0]])

    def test_owns_the_triangle_snapshot(self):
        triangles = np.array([[[0.0, 0, 0], [1, 0, 0], [0, 1, 0]]])
        factory = native_proximity.index_factory()
        assert factory is not None
        index = factory(triangles, None)
        triangles[:] += 10

        distance, _ = index.closest(np.array([[0.25, 0.25, 1.0]]), 1, None)

        np.testing.assert_array_equal(distance, [1.0])

    def test_stops_at_the_triangle_budget(self):
        mesh = tetrahedron()
        factory = native_proximity.index_factory()
        assert factory is not None
        index = SurfaceProximity(
            prepare_surface(mesh.vertices, mesh.faces), index_factory=factory
        )

        with pytest.raises(GeometryError, match="proximity_work_limit"):
            index.closest(np.zeros((2, 3)), max_work=7)

    def test_refuses_an_expired_build(self):
        factory = native_proximity.index_factory()
        assert factory is not None

        with pytest.raises(GeometryError, match="verification_time_limit"):
            factory(np.ones((1, 3, 3)), 0.0)

    def test_stops_an_expired_query(self):
        factory = native_proximity.index_factory()
        assert factory is not None
        index = factory(np.eye(3)[None], None)

        with pytest.raises(GeometryError, match="verification_time_limit"):
            index.closest(np.ones((1, 3)), 1, 0.0)

    @pytest.mark.parametrize(
        "triangles",
        [np.ones((0, 3, 3)), np.ones((3, 3)), np.ones((3, 3, 3))[::2]],
        ids=["empty", "wrong-shape", "strided"],
    )
    def test_rejects_malformed_triangle_buffers(self, triangles):
        module = native_render.kernels()
        assert module is not None

        with pytest.raises(ValueError, match="invalid_proximity_triangles"):
            module.SurfaceIndex(triangles, None)

    @pytest.mark.parametrize(
        "points",
        [
            np.empty((0, 3)),
            np.zeros((5001, 3)),
            np.zeros((4, 2)),
            np.ones((4, 3))[::2],
            np.full((1, 3), np.inf),
        ],
        ids=["empty", "over-limit", "wrong-shape", "strided", "nonfinite"],
    )
    def test_rejects_malformed_query_buffers(self, points):
        module = native_render.kernels()
        assert module is not None
        index = module.SurfaceIndex(np.eye(3)[None], None)

        with pytest.raises(ValueError, match="invalid_proximity_points"):
            index.closest(points, 32, None)

    @pytest.mark.parametrize("budget", [0, 32_000_001])
    def test_rejects_invalid_work_caps(self, budget):
        module = native_render.kernels()
        assert module is not None
        index = module.SurfaceIndex(np.eye(3)[None], None)

        with pytest.raises(ValueError, match="invalid_proximity_budget"):
            index.closest(np.ones((1, 3)), budget, None)

    def test_rejects_nonfinite_triangles(self):
        factory = native_proximity.index_factory()
        assert factory is not None

        with pytest.raises(GeometryError, match="numeric_range"):
            factory(np.full((1, 3, 3), np.nan), None)


@pytest.mark.usefixtures("with_native_extension")
class TestCloudIndex:
    def test_preserves_cloud_scores(self):
        mesh = tetrahedron().subdivide().subdivide()
        other = mesh.copy()
        other.vertices[0] += [0.05, 0.02, -0.01]
        left, right = (
            cloud.surface_cloud(prepare_surface(m.vertices, m.faces))
            for m in (mesh, other)
        )
        factory = native_proximity.cloud_index_factory()
        assert factory is not None

        for score in (cloud.rank_score, cloud.alignment_score, cloud.rejects):
            assert score(left, right, index_factory=factory) == score(left, right)

    def test_matches_every_orthogonal_probe(self):
        from scipy.spatial import KDTree

        rng = np.random.default_rng(42)
        target = rng.normal(size=(512, 3))
        samples = rng.normal(size=(49, 256, 3))[:, ::2]
        expected = KDTree(target).query(samples, workers=1)
        factory = native_proximity.cloud_index_factory()
        assert factory is not None
        index = factory(target)
        target.fill(0)

        distances, indices = index.query(samples, workers=1)

        np.testing.assert_array_equal(distances, expected[0])
        np.testing.assert_array_equal(indices, expected[1])

    def test_defers_a_tied_neighbor_to_scipy(self):
        from scipy.spatial import KDTree

        target = np.zeros((512, 3))
        target[:, 0] = np.arange(512) - 255.5
        samples = np.zeros((2, 3))
        samples[0, 0] = 4.5
        module = native_render.kernels()
        assert module is not None
        assert module.CloudIndex(target).query(samples) is None
        expected = KDTree(target).query(samples, workers=1)
        factory = native_proximity.cloud_index_factory()
        assert factory is not None
        index = factory(target)
        target.fill(0)

        distances, indices = index.query(samples, workers=1)

        np.testing.assert_array_equal(distances, expected[0])
        np.testing.assert_array_equal(indices, expected[1])

    @pytest.mark.parametrize(
        "target",
        [
            np.ones((511, 3)),
            np.ones((513, 3)),
            np.ones((512, 2)),
            np.ones((512, 6))[:, ::2],
            np.full((512, 3), np.inf),
        ],
    )
    def test_refuses_invalid_cloud_targets(self, target):
        module = native_render.kernels()
        assert module is not None

        with pytest.raises(ValueError, match="invalid_cloud_target"):
            module.CloudIndex(target)

    @pytest.mark.parametrize(
        "samples",
        [
            np.empty((0, 3)),
            np.ones((49 * 128 + 1, 3)),
            np.ones((1, 2)),
            np.ones((6, 3))[::2],
            np.full((1, 3), np.nan),
        ],
    )
    def test_refuses_invalid_cloud_queries(self, samples):
        module = native_render.kernels()
        assert module is not None
        index = module.CloudIndex(np.zeros((512, 3)))

        with pytest.raises(ValueError, match="invalid_cloud_samples"):
            index.query(samples)
