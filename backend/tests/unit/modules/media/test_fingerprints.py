"""Fingerprint generation preserves canonical evidence and valid terminal states."""

import hashlib
from types import ModuleType
from unittest.mock import Mock

import numpy as np
import pytest
from printstash_core.mesh.similarity import fingerprint

from app.modules.media import fingerprints, native_render
from app.modules.media.fingerprints import (
    FingerprintRecord,
    FingerprintResult,
    FingerprintResultState,
)
from app.modules.media.mesh_facts import FingerprintFailureCode
from tests.factories.geometry import tetrahedron
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
)


class TestFingerprintResult:
    @pytest.mark.parametrize(
        "state",
        [
            "ready",
            "partial",
            "failed",
            "unsupported",
            "unknown",
            "pending",
            "",
            None,
            True,
            1,
            [],
            {},
        ],
    )
    def test_rejects_a_state_outside_the_enum(self, state):
        with pytest.raises(TypeError, match="fingerprint_state"):
            FingerprintResult(state=state)

    @pytest.mark.parametrize(
        ("state", "records", "cause"),
        [
            (
                FingerprintResultState.READY,
                (FingerprintRecord(0, 1, {"recipe": {"complete_geometry": True}}, ()),),
                None,
            ),
            (
                FingerprintResultState.PARTIAL,
                (
                    FingerprintRecord(
                        0, 1, {"recipe": {"complete_geometry": False}, "keys": None}, ()
                    ),
                ),
                FingerprintFailureCode.SAMPLED_SOURCE,
            ),
            (FingerprintResultState.FAILED, (), FingerprintFailureCode.INVALID_SOURCE),
            (
                FingerprintResultState.UNSUPPORTED,
                (),
                FingerprintFailureCode.STEP_UNAVAILABLE,
            ),
        ],
    )
    def test_accepts_valid_terminal_outcome(self, state, records, cause):
        result = FingerprintResult(state, records, cause)
        assert (result.state, result.records, result.failure_code) == (
            state,
            records,
            cause,
        )

    @pytest.mark.parametrize(
        "code", ["made_up_failure", "invalid_source", True, 1, {}, []]
    )
    def test_rejects_failure_cause_outside_the_enum(self, code):
        with pytest.raises(TypeError, match="fingerprint_failure"):
            FingerprintResult(FingerprintResultState.FAILED, failure_code=code)

    @pytest.mark.parametrize(
        "state", [FingerprintResultState.READY, FingerprintResultState.PARTIAL]
    )
    def test_rejects_success_without_records(self, state):
        with pytest.raises(ValueError, match="fingerprint_records"):
            FingerprintResult(state)

    @pytest.mark.parametrize(
        "state", [FingerprintResultState.FAILED, FingerprintResultState.UNSUPPORTED]
    )
    def test_rejects_records_on_failure(self, state):
        record = FingerprintRecord(0, 1, {"recipe": {"complete_geometry": True}}, ())
        with pytest.raises(ValueError, match="fingerprint_records"):
            FingerprintResult(state, (record,), FingerprintFailureCode.INVALID_SOURCE)

    @pytest.mark.parametrize(
        "state", [FingerprintResultState.FAILED, FingerprintResultState.UNSUPPORTED]
    )
    def test_rejects_failure_without_cause(self, state):
        with pytest.raises(ValueError, match="fingerprint_failure"):
            FingerprintResult(state)

    def test_rejects_ready_with_failure_cause(self):
        record = FingerprintRecord(0, 1, {"recipe": {"complete_geometry": True}}, ())
        with pytest.raises(ValueError, match="fingerprint_failure"):
            FingerprintResult(
                FingerprintResultState.READY,
                (record,),
                FingerprintFailureCode.INVALID_SOURCE,
            )

    @pytest.mark.parametrize("cause", [None, FingerprintFailureCode.INVALID_SOURCE])
    def test_rejects_partial_without_sampling_cause(self, cause):
        record = FingerprintRecord(
            0, 1, {"recipe": {"complete_geometry": False}, "keys": None}, ()
        )
        with pytest.raises(ValueError, match="fingerprint_sampling"):
            FingerprintResult(FingerprintResultState.PARTIAL, (record,), cause)

    def test_rejects_partial_with_complete_recipe(self):
        record = FingerprintRecord(
            0, 1, {"recipe": {"complete_geometry": True}, "keys": None}, ()
        )
        with pytest.raises(ValueError, match="fingerprint_sampling"):
            FingerprintResult(
                FingerprintResultState.PARTIAL,
                (record,),
                FingerprintFailureCode.SAMPLED_SOURCE,
            )

    def test_rejects_duplicate_component_indices(self):
        whole = FingerprintRecord(0, 1, {"recipe": {"complete_geometry": True}}, ())
        component = FingerprintRecord(
            1,
            1,
            {"recipe": {"complete_geometry": True}},
            ({"resource_id": "1", "transform": []},),
        )
        with pytest.raises(ValueError, match="fingerprint_component"):
            FingerprintResult(
                FingerprintResultState.READY, (whole, component, component)
            )


class TestFingerprintRecord:
    @pytest.mark.parametrize(
        ("index", "count"), [(-1, 1), (True, 1), (0, 0), (0, True), (0, -1)]
    )
    def test_rejects_invalid_record_identity(self, index, count):
        with pytest.raises(ValueError, match="fingerprint_record"):
            FingerprintRecord(index, count, {"recipe": {}}, ())

    def test_rejects_empty_descriptor_values(self):
        with pytest.raises(ValueError, match="fingerprint_record"):
            FingerprintRecord(0, 1, {}, ())

    def test_rejects_component_instance_count_mismatch(self):
        with pytest.raises(ValueError, match="fingerprint_record"):
            FingerprintRecord(1, 2, {"recipe": {}}, ({"resource_id": "1"},))


class TestPortableCanonicalHash:
    @pytest.mark.parametrize("module", [None, ModuleType("printstash_native")])
    def test_keeps_portable_hashes_without_the_native_kernel(self, module, monkeypatch):
        monkeypatch.setattr(native_render, "kernels", lambda: module)
        mesh = tetrahedron()
        expected = fingerprint.fingerprint_mesh(mesh.vertices, mesh.faces)

        values = fingerprints._describe(mesh.vertices, mesh.faces, partial=False)

        assert fingerprints._canonical_kernel() is None
        assert expected.keys is not None
        assert values["keys"]["physical"] == expected.keys.physical
        assert values["keys"]["normalized"] == expected.keys.normalized
        assert values["recipe"]["d2_seed"] == expected.d2.seed

    def test_leaves_ambiguous_frames_without_retrieval_keys(self):
        import trimesh

        mesh = trimesh.creation.box()
        kernel = Mock(side_effect=AssertionError("unexpected canonical frame"))

        result = fingerprint.analyze_mesh(
            mesh.vertices, mesh.faces, canonical_kernel=kernel
        )

        kernel.assert_not_called()
        assert result.fingerprint.ambiguous_frame
        assert result.fingerprint.keys is None
        assert result.canonical_mesh is None


@pytest.mark.usefixtures("with_native_extension")
class TestNativeCanonicalHash:
    def _assert_matches(self, vertices, faces, diagonal):
        expected, triangles, data = fingerprint.canonical_geometry_keys(
            vertices, faces, diagonal
        )
        kernel = fingerprints._canonical_kernel()
        assert kernel is not None

        keys, mesh, seed = fingerprint._canonical_geometry_keys(
            vertices, faces, diagonal, kernel=kernel
        )

        assert keys == expected
        assert seed == int.from_bytes(hashlib.sha256(data).digest()[:8], "little")
        assert mesh.triangles().tobytes() == triangles.tobytes()

    def test_preserves_the_original_order_of_grid_ties(self):
        # Distinct exact corners coincide in both grids. Input order breaks
        # face ties even when the last partial hash block starts mid-pattern.
        vertices = np.array(
            [[0.200011] * 3, [0.200012] * 3, [-0.4, -0.0, 0.1], [0.0, 0.0, -0.3]]
        )
        faces = np.tile([[1, 0, 2], [0, 1, 2], [2, 0, 1], [1, 2, 3]], (4097, 1))
        faces.flags.writeable = vertices.flags.writeable = False

        self._assert_matches(vertices, faces, 1.0)

    @pytest.mark.parametrize("direction", [-np.inf, np.inf])
    def test_matches_both_signed_grid_boundaries(self, direction):
        boundary = np.arange(-12, 12, dtype=np.float64).reshape(-1, 3) * 0.00005
        vertices = np.vstack([boundary, np.nextafter(boundary, direction)])
        faces = np.random.default_rng(16).integers(0, len(vertices), (513, 3))
        self._assert_matches(vertices[::-1], faces[::-1], 1.234567e-12)

    def test_preserves_the_canonical_fingerprint(self, monkeypatch):
        mesh = tetrahedron()
        expected = fingerprint.analyze_mesh(mesh.vertices, mesh.faces)
        kernel = fingerprints._canonical_kernel()
        assert kernel is not None

        actual = fingerprint.analyze_mesh(
            mesh.vertices, mesh.faces, canonical_kernel=kernel
        )

        assert actual.fingerprint == expected.fingerprint
        assert actual.canonical_mesh is not None
        assert expected.canonical_mesh is not None
        assert (
            actual.canonical_mesh.triangles().tobytes()
            == expected.canonical_mesh.triangles().tobytes()
        )

        module = native_render.kernels()
        assert module is not None
        compute = Mock(wraps=module.canonical_geometry)
        monkeypatch.setattr(module, "canonical_geometry", compute)
        values = fingerprints._describe(mesh.vertices, mesh.faces, partial=False)

        compute.assert_called_once()
        assert expected.fingerprint.keys is not None
        assert values["keys"]["physical"] == expected.fingerprint.keys.physical
        assert values["keys"]["normalized"] == expected.fingerprint.keys.normalized
        assert values["recipe"]["d2_seed"] == expected.fingerprint.d2.seed

    @pytest.mark.parametrize("shape", [(0, 3), (6,), (2, 4), (2_000_001, 3), (4, 3)])
    def test_refuses_unsupported_grid_buffers(self, shape):
        module = native_render.kernels()
        assert module is not None
        vertices = np.zeros((3, 3), np.float64)
        faces = np.empty(shape, np.int64)
        if shape == (4, 3):
            faces = faces[::-1]

        with pytest.raises(ValueError, match="invalid_canonical_geometry"):
            module.canonical_geometry(vertices, faces, 1e-4, b"version", b"1")

    @pytest.mark.parametrize(
        ("value", "index", "step"),
        [
            (0.0, -1, 1e-4),
            (0.0, 3, 1e-4),
            (0.0, 2**32, 1e-4),
            (np.nan, 0, 1e-4),
            (np.inf, 0, 1e-4),
            (4.0, 0, 1e-4),
            (0.1, 0, 0.0),
            (0.1, 0, np.nan),
        ],
    )
    def test_refuses_invalid_canonical_geometry(self, value, index, step):
        module = native_render.kernels()
        assert module is not None
        vertices = np.full((3, 3), value, np.float64)
        faces = np.array([[index, 1, 2]], dtype=np.int64)

        with pytest.raises(ValueError, match="invalid_canonical_geometry"):
            module.canonical_geometry(vertices, faces, step, b"version", b"1")
