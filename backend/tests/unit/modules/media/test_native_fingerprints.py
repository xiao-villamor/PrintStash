"""The native face permutation must preserve the canonical sample as well as hashes."""

from __future__ import annotations

from types import ModuleType
from unittest.mock import Mock

import numpy as np
import pytest
from printstash_core.mesh.similarity import fingerprint

from app.modules.media import fingerprints, native_render
from tests.factories.geometry import tetrahedron
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
)


class TestFallback:
    @pytest.mark.parametrize("module", [None, ModuleType("printstash_native")])
    def test_keeps_portable_hashes_without_corner_order(self, module, monkeypatch):
        monkeypatch.setattr(native_render, "kernels", lambda: module)
        mesh = tetrahedron()
        expected = fingerprint.fingerprint_mesh(mesh.vertices, mesh.faces)

        values = fingerprints._describe(mesh.vertices, mesh.faces, partial=False)

        assert fingerprints._corner_order() is None
        assert expected.keys is not None
        assert values["keys"]["physical"] == expected.keys.physical
        assert values["keys"]["normalized"] == expected.keys.normalized
        assert values["recipe"]["d2_seed"] == expected.d2.seed


@pytest.mark.usefixtures("with_native_extension")
class TestNativeCornerOrder:
    @pytest.mark.parametrize("insensitive", [False, True])
    def test_preserves_face_and_corner_ties(self, insensitive):
        cells = np.random.default_rng(16).integers(-4, 5, (65_537, 3), dtype=np.int64)
        cells[0] = [np.iinfo(np.int64).max, 0, np.iinfo(np.int64).min]
        cells[1:4] = [[2, 1, 1], [1, 1, 2], [1, 2, 1]]
        cells.flags.writeable = False
        corners = np.arange(cells.size).reshape(cells.shape)
        expected = fingerprint._ordered_faces(cells, corners, insensitive=insensitive)
        order = fingerprints._corner_order()
        assert order is not None

        actual = order(cells, insensitive)

        np.testing.assert_array_equal(actual, expected)

    def test_preserves_keys_seed_and_sampling_order(self, monkeypatch):
        mesh = tetrahedron()
        expected = fingerprint.analyze_mesh(mesh.vertices, mesh.faces)
        order = fingerprints._corner_order()
        assert order is not None

        actual = fingerprint.analyze_mesh(mesh.vertices, mesh.faces, corner_order=order)

        assert actual.fingerprint == expected.fingerprint
        assert actual.canonical_triangles is not None
        assert expected.canonical_triangles is not None
        assert (
            actual.canonical_triangles.tobytes()
            == expected.canonical_triangles.tobytes()
        )

        module = native_render.kernels()
        assert module is not None
        permute = Mock(wraps=module.canonical_corner_order)
        monkeypatch.setattr(module, "canonical_corner_order", permute)
        values = fingerprints._describe(mesh.vertices, mesh.faces, partial=False)

        # Four frames, each with two grid offsets and both winding policies.
        assert [call.args[1] for call in permute.call_args_list] == [False, True] * 8
        assert expected.fingerprint.keys is not None
        assert values["keys"]["physical"] == expected.fingerprint.keys.physical
        assert values["keys"]["normalized"] == expected.fingerprint.keys.normalized
        assert values["recipe"]["d2_seed"] == expected.fingerprint.d2.seed

    @pytest.mark.parametrize("shape", [(0, 3), (6,), (2, 4), (2_000_001, 3), (4, 3)])
    def test_refuses_unsupported_grid_buffers(self, shape):
        module = native_render.kernels()
        assert module is not None
        cells = np.empty(shape, np.int64)
        if shape == (4, 3):
            cells = cells[::-1]

        with pytest.raises(ValueError, match="invalid_grid_cells"):
            module.canonical_corner_order(cells, False)
