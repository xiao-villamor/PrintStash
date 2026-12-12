"""Voxel evidence preserves holes and distinguishes surface from solid fill."""

from __future__ import annotations

import numpy as np
import pytest

from printstash_core.mesh.similarity.fingerprint import GeometryError
from printstash_core.mesh.similarity.voxel import _projection_batches, voxelize


class TestVoxelize:
    def test_bounds_column_work_for_broad_facets(self):
        triangles = np.tile([[0.0, 0, 0], [64, 0, 1], [0, 64, 1]], (65, 1, 1))

        work = [
            int(counts.sum())
            for _, _, _, counts in _projection_batches(triangles, [0, 1, 2], 64, None)
        ]

        assert sum(work) == 65 * 64**2
        assert max(work) <= 16_384

    def test_stops_after_verification_deadline(self, cube):
        with pytest.raises(GeometryError, match="verification_time_limit"):
            voxelize(*cube, half_width=2, deadline=0.0)

    def test_fills_closed_cube(self, cube):
        vertices, faces = cube

        grid = voxelize(vertices, faces, half_width=2)

        assert grid.shape == (64, 64, 64)
        assert grid[32, 32, 32]
        assert not grid[0, 0, 0]
        assert grid.sum() == 32 * 32 * 33

    def test_preserves_hollow_interior(self, cube):
        vertices, faces = cube
        hollow_vertices = np.vstack((vertices, vertices * 0.5))
        hollow_faces = np.vstack((faces, faces[:, ::-1] + 8))

        grid = voxelize(hollow_vertices, hollow_faces, half_width=2)

        assert not grid[32, 32, 32]
        assert grid[18, 32, 32]

    def test_keeps_open_surface_unfilled(self, cube):
        vertices, faces = cube

        grid = voxelize(vertices, faces, half_width=2, fill=False)

        assert not grid[32, 32, 32]
        for axis in range(3):
            for wall in (16, 48):
                point = [32, 32, 32]
                point[axis] = wall
                assert grid[tuple(point)]
        assert 32 * 32 * 5 < grid.sum() <= 32 * 32 * 6

    @pytest.mark.parametrize("fill", [True, False], ids=["solid", "shell"])
    def test_keeps_crossings_across_empty_batches(self, cube, fill):
        vertices, faces = cube
        # The same two walls span a long run of faces with no projected area.
        empty = np.zeros((4101, 3), dtype=faces.dtype)
        padded = np.vstack((faces[:6], empty, faces[6:]))

        result = voxelize(vertices, padded, half_width=2, fill=fill)

        expected = voxelize(vertices, faces, half_width=2, fill=fill)
        np.testing.assert_array_equal(result, expected)

    def test_ignores_distant_faces_beyond_the_index_range(self):
        vertices = np.array([[1e16, 0, 0], [1e19, 0, 0], [1e16, 1, 0]])

        with np.errstate(over="raise", invalid="raise"):
            grid = voxelize(vertices, np.array([[0, 1, 2]]), half_width=1)

        assert not grid.any()

    def test_clips_extreme_depths_to_the_last_surface_layer(self):
        vertices = np.array([[-1, -1, 1e19], [1, -1, 1e19], [-1, 1, 1e19]])

        with np.errstate(over="raise", invalid="raise"):
            grid = voxelize(vertices, np.array([[0, 1, 2]]), half_width=1)

        assert grid[:, :, -1].any()
        assert not grid[:, :, :-1].any()

    def test_handles_empty_projection(self):
        grid = voxelize(np.zeros((3, 3)), np.array([[0, 1, 2]]), half_width=1)

        assert not grid.any()

    @pytest.mark.parametrize("width", [0, -1, np.inf, np.nan], ids=str)
    def test_rejects_invalid_cube(self, cube, width):
        with pytest.raises(GeometryError, match="invalid_voxel_recipe"):
            voxelize(*cube, half_width=width)

    def test_rejects_excessive_crossings(self, cube):
        vertices, faces = cube
        repeated_faces = np.tile(faces, (1000, 1))

        with pytest.raises(GeometryError, match="voxel_resource_limit"):
            voxelize(vertices, repeated_faces, half_width=1.01)
