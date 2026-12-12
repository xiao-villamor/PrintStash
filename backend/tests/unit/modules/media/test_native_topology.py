"""A facet weld must only affect the measurement, never the source geometry."""

from __future__ import annotations

import numpy as np
import pytest
from printstash_core.mesh.measurements import VolumeMeasured

from app.modules.media import native_render, native_stl
from app.modules.media.array_measurements import geometry_from_arrays
from app.modules.media.visual_loading import VisualMesh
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


def _facets(triangles) -> VisualMesh:
    vertices = np.array(triangles, dtype=np.float64, order="C").reshape(-1, 3)
    return VisualMesh(vertices, np.arange(len(vertices), dtype=np.int64).reshape(-1, 3))


@pytest.mark.usefixtures("with_native_extension")
class TestNativeTopology:
    @pytest.mark.parametrize(
        "kind",
        [
            "closed",
            "inverted",
            "open",
            "inconsistent",
            "collapsed",
            "nonmanifold",
            "cavity",
        ],
    )
    def test_preserves_facet_measurements(self, kind, monkeypatch):
        triangles = np.array(tetrahedron().triangles)
        if kind == "inverted":
            triangles = triangles[:, ::-1]
        elif kind == "open":
            triangles = triangles[:-1]
        elif kind == "inconsistent":
            triangles[0] = triangles[0, ::-1]
        elif kind == "collapsed":
            triangles[:, :, 0] += 1e15
        elif kind == "nonmanifold":
            triangles = np.vstack([triangles, triangles[:1]])
        elif kind == "cavity":
            inner = triangles[:, ::-1] * 0.1 + [2, 4, 5]
            triangles = np.vstack([triangles, inner]) + [1e9, -1e9, 1e9]
        source = _facets(triangles)
        vertices, faces = source.vertices.copy(), source.faces.copy()
        with monkeypatch.context() as patch:
            patch.delattr(native_render.kernels(), "facet_topology")
            expected = geometry_from_arrays(source)

        actual = geometry_from_arrays(source)

        assert actual == expected
        np.testing.assert_array_equal(source.vertices, vertices)
        np.testing.assert_array_equal(source.faces, faces)

    def test_uses_first_source_vertex_in_each_weld(self):
        source = _facets(tetrahedron().triangles)
        # Reorder the faces so that vertex 0 occurs after the other two
        # representatives of its key. A half-way value rounds to even.
        source.vertices[0, 0] = 5e-9
        faces = source.faces[::-1].copy()

        result = native_stl.facet_topology(source.vertices, faces)

        assert isinstance(result, tuple)
        mapped, _ = result
        np.testing.assert_array_equal(
            mapped, [[2, 1, 5], [0, 5, 1], [0, 2, 5], [0, 1, 2]]
        )

    @pytest.mark.parametrize("degenerate", [False, True])
    def test_accepts_the_vertex_bound_for_paired_edges(self, degenerate):
        a, b, c = np.eye(3)
        triangles = [[a, a, b], [a, a, c]] if degenerate else [[a, b, c], [c, b, a]]
        source = _facets(triangles)

        result = native_stl.facet_topology(source.vertices, source.faces)

        assert isinstance(result, tuple)
        np.testing.assert_array_equal(result[1], [0, 0])

    def test_uses_the_first_face_of_each_shell(self):
        triangles = tetrahedron().triangles
        source = _facets(np.stack([triangles, triangles + 100], axis=1))

        result = native_stl.facet_topology(source.vertices, source.faces)

        assert isinstance(result, tuple)
        np.testing.assert_array_equal(result[1], [0, 1, 0, 1, 0, 1, 0, 1])

    @pytest.mark.parametrize("layout", ["indexed", "unused", "strided"])
    def test_skips_native_welding_for_other_layouts(self, layout, monkeypatch):
        mesh = tetrahedron()
        source = _facets(mesh.triangles)
        if layout == "indexed":
            source = VisualMesh(np.asarray(mesh.vertices), np.asarray(mesh.faces))
        elif layout == "unused":
            source = VisualMesh(np.vstack([source.vertices, [[1e9] * 3]]), source.faces)
        else:
            source = VisualMesh(
                np.repeat(source.vertices, 2, axis=0)[::2], source.faces
            )

        def unexpected(*args):
            pytest.fail("unexpected native facet call")

        monkeypatch.setattr(native_render.kernels(), "facet_topology", unexpected)

        assert geometry_from_arrays(source).volume == VolumeMeasured(1000)

    def test_propagates_a_native_topology_failure(self, monkeypatch):
        def fail(*args):
            raise RuntimeError("facet failure")

        monkeypatch.setattr(native_render.kernels(), "facet_topology", fail)

        with pytest.raises(RuntimeError, match="facet failure"):
            geometry_from_arrays(_facets(tetrahedron().triangles))

    @pytest.mark.parametrize(
        "defect",
        [
            "empty",
            "large",
            "faces",
            "vertices",
            "strided",
            "nan",
            "duplicate",
            "negative",
            "past-end",
        ],
    )
    def test_rejects_invalid_facet_buffers(self, defect):
        source = _facets(tetrahedron().triangles)
        vertices, faces = source.vertices, source.faces
        if defect == "empty":
            vertices, faces = vertices[:0], faces[:0]
        elif defect == "large":
            faces = np.empty((2_000_001, 3), dtype=np.int64)
        elif defect == "faces":
            faces = faces.reshape(-1, 2)
        elif defect == "vertices":
            vertices = vertices[:-1]
        elif defect == "strided":
            faces = faces[::-1]
        elif defect == "nan":
            vertices[0, 0] = np.nan
        elif defect == "duplicate":
            faces[0, 0] = faces[0, 1]
        elif defect == "negative":
            faces[-1, -1] = -1
        else:
            faces[0, 0] = len(vertices)
        module = native_render.kernels()
        assert module is not None

        with pytest.raises(ValueError, match="invalid_facet"):
            module.facet_topology(vertices, faces)


class TestPortableFacetPath:
    @pytest.mark.parametrize(
        "extension", ["with_native_extension", "without_native_extension"]
    )
    def test_keeps_the_portable_facet_path_without_a_kernel(
        self, extension, request, monkeypatch
    ):
        request.getfixturevalue(extension)
        if extension == "with_native_extension":
            monkeypatch.delattr(native_render.kernels(), "facet_topology")

        assert geometry_from_arrays(
            _facets(tetrahedron().triangles)
        ).volume == VolumeMeasured(1000)
