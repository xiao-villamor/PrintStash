"""Fingerprint and verification metrics agree on all indexed edge incidences."""

from types import ModuleType
from unittest.mock import Mock

import numpy as np
import pytest
from printstash_core.mesh.similarity import fingerprint

from app.modules.media import fingerprints, geometry_analysis, native_render
from tests.factories.geometry import tetrahedron
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
)


class TestPortableEdges:
    @pytest.mark.parametrize("module", [None, ModuleType("printstash_native")])
    def test_keeps_portable_edges_without_the_extension(self, monkeypatch, module):
        monkeypatch.setattr(native_render, "kernels", lambda: module)
        mesh = tetrahedron()
        assert native_render.edge_counter() is None

        values = fingerprints._describe(mesh.vertices, mesh.faces, partial=False)

        assert values["euler_characteristic"] == 2
        assert values["watertight"] and values["winding_consistent"]


@pytest.mark.usefixtures("with_native_extension")
class TestNativeEdges:
    def test_matches_portable_edge_counts(self):
        count = native_render.edge_counter()
        assert count is not None
        rng = np.random.default_rng(763)
        fan = np.arange(1, 2001)
        for faces in (
            np.asarray(tetrahedron().faces),
            np.array([[0, 1, 2], [1, 2, 0], [1, 0, 3]]),
            np.array([[99, 1234, 99], [99, 1234, 1234]]),
            np.column_stack((np.zeros_like(fan), fan, np.roll(fan, 1))),
            rng.integers(0, 101, (5000, 3)),
        ):
            for order in (faces, faces[::-1, ::-1]):
                assert count(order, int(faces.max()) + 1) == fingerprint._edge_counts(
                    order
                )

    def test_validates_edge_buffers(self):
        module = native_render.kernels()
        assert module is not None
        ok = np.array([[0, 1, 2], [0, 2, 3]], dtype=np.int64)
        for invalid, vertices in (
            (ok[:0], 4),
            (ok.ravel(), 4),
            (ok.T.copy(), 4),
            (ok[::-1], 4),
            (np.empty((2_000_001, 3), np.int64), 4),
            (ok, 0),
            (ok, 6_000_001),
            (ok, 3),
            (ok - 1, 4),
            (ok + 2**32, 4),
        ):
            with pytest.raises(ValueError, match="invalid_indexed_edges"):
                module.indexed_edges(invalid, vertices)
        with pytest.raises(BufferError):
            module.indexed_edges(ok.astype(np.float64), 4)

    @pytest.mark.parametrize(
        ("consumer", "calls"), [("fingerprint", 1), ("verification", 2)]
    )
    def test_preserves_each_consumer_of_edge_counts(
        self, tmp_path, monkeypatch, consumer, calls
    ):
        mesh = tetrahedron()
        path = tmp_path / "tetrahedron.stl"
        if consumer == "verification":
            mesh.export(path)
        module = native_render.kernels()
        assert module is not None
        compute = Mock(wraps=module.indexed_edges)

        def result():
            if consumer == "fingerprint":
                return fingerprints._describe(mesh.vertices, mesh.faces, partial=False)
            return geometry_analysis.verify_paths(
                path, path, first_type="stl", second_type="stl", sample_points=256
            )

        with monkeypatch.context() as portable:
            portable.delattr(module, "indexed_edges")
            expected = result()

        monkeypatch.setattr(module, "indexed_edges", compute)
        assert result() == expected
        assert compute.call_count == calls
