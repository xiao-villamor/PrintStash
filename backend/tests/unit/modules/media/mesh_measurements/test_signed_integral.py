"""Signed resource integrals retain orientation until the scene aggregate."""

import math

import numpy as np
import pytest
import trimesh
from printstash_core.mesh.measurements import (
    VolumeMeasured,
    VolumeUnavailable,
    VolumeUnavailableCause,
)

from app.modules.media import mesh_measurements
from app.modules.media.mesh_measurements import geometry_from_mesh, signed_mesh_integral


class TestSignedMeshIntegral:
    def test_preserves_canonical_volume_for_fractional_coordinates(self):
        mesh = trimesh.creation.icosphere(subdivisions=5, radius=2.13)
        mesh.apply_scale([0.3, 1.7, 2.9])
        mesh.apply_translation([1e6, -2e6, 3e6])
        # Preserve Trimesh's volume term exactly, including its rounding at
        # each batch boundary. This closed shape has one component.
        local = np.asarray(mesh.vertices) - mesh.vertices[mesh.faces[0, 0]]
        expected = math.fsum(
            float(
                trimesh.triangles.mass_properties(
                    local[mesh.faces[start : start + 4096]],
                    center_mass=np.zeros(3),
                    skip_inertia=True,
                ).volume
            )
            for start in range(0, len(mesh.faces), 4096)
        )

        assert signed_mesh_integral(mesh) == expected

    def test_preserves_negative_closed_integral(self):
        mesh = trimesh.creation.box(extents=[1, 2, 3])
        mesh.faces = mesh.faces[:, ::-1]
        assert signed_mesh_integral(mesh) == -6.0
        assert geometry_from_mesh(mesh).volume == VolumeUnavailable(
            VolumeUnavailableCause.NON_POSITIVE_INTEGRAL
        )

    def test_preserves_zero_signed_aggregate(self):
        outer = trimesh.creation.box()
        inner = outer.copy()
        inner.faces = inner.faces[:, ::-1]
        mesh = trimesh.util.concatenate([outer, inner])
        assert signed_mesh_integral(mesh) == 0.0
        assert geometry_from_mesh(mesh).volume == VolumeUnavailable(
            VolumeUnavailableCause.NON_POSITIVE_INTEGRAL
        )

    def test_preserves_large_offset_component_precision(self):
        first = trimesh.creation.box(extents=[1, 2, 3])
        first.apply_translation([1e15, 1e15, 1e15])
        second = trimesh.creation.box(extents=[1, 2, 3])
        second.apply_translation([-1e15, -1e15, -1e15])
        mesh = trimesh.util.concatenate([first, second])
        assert signed_mesh_integral(mesh) == 12.0
        assert geometry_from_mesh(mesh).volume == VolumeMeasured(12.0)

    @pytest.mark.parametrize(
        "integral",
        [
            pytest.param(float("nan"), id="nan"),
            pytest.param(float("inf"), id="infinite"),
        ],
    )
    def test_refuses_nonfinite_batch_integral(self, monkeypatch, integral):
        def nonfinite(*args, **kwargs):
            return integral

        monkeypatch.setattr(mesh_measurements, "signed_batch_volume", nonfinite)
        mesh = trimesh.creation.box()
        assert signed_mesh_integral(mesh) == VolumeUnavailable(
            VolumeUnavailableCause.NONFINITE_INTEGRAL
        )

    def test_preserves_source_buffers(self):
        mesh = trimesh.creation.icosphere(subdivisions=4)
        vertices, faces = mesh.vertices.copy(), mesh.faces.copy()
        assert isinstance(signed_mesh_integral(mesh), float)
        np.testing.assert_array_equal(mesh.vertices, vertices)
        np.testing.assert_array_equal(mesh.faces, faces)

    def test_preserves_signed_integral_across_facet_batches(self, monkeypatch):
        cube = trimesh.creation.box(extents=[1, 2, 3])
        meshes = [cube] * 1025
        source = trimesh.util.concatenate(meshes)
        original = mesh_measurements.signed_batch_volume
        lengths = []

        def bounded_integral(vertices, faces, origins):
            assert len(origins) == len(faces)
            lengths.append(len(faces))
            return original(vertices, faces, origins)

        monkeypatch.setattr(mesh_measurements, "signed_batch_volume", bounded_integral)
        assert signed_mesh_integral(source) == 6150.0
        assert max(lengths) <= 4096
        assert len(lengths) == 4
