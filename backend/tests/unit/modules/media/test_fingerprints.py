"""Fingerprint generation preserves canonical evidence and valid terminal states."""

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


class TestPortableCornerOrder:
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
    def test_preserves_the_original_order_of_grid_ties(self, insensitive):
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

    def test_preserves_the_canonical_fingerprint(self, monkeypatch):
        mesh = tetrahedron()
        expected = fingerprint.analyze_mesh(mesh.vertices, mesh.faces)
        order = fingerprints._corner_order()
        assert order is not None

        actual = fingerprint.analyze_mesh(mesh.vertices, mesh.faces, corner_order=order)

        assert actual.fingerprint == expected.fingerprint
        assert actual.canonical_mesh is not None
        assert expected.canonical_mesh is not None
        assert (
            actual.canonical_mesh.triangles().tobytes()
            == expected.canonical_mesh.triangles().tobytes()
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
