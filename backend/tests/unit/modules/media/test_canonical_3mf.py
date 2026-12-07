"""The adapter between the native canonical 3MF writer and derivative failures."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from app.modules.media import canonical_3mf
from app.modules.media.mesh_contracts import ThumbnailFailureReason


class TestFailureReason:
    @pytest.mark.parametrize(
        ("refusal", "reason"),
        [
            (("invalid", "invalid_stl"), ThumbnailFailureReason.INVALID_SOURCE),
            (("invalid", "invalid_3mf"), ThumbnailFailureReason.INVALID_SOURCE),
            (("invalid", "empty_scene"), ThumbnailFailureReason.NO_GEOMETRY),
            (
                ("unsupported_capability", "unsupported_capability"),
                ThumbnailFailureReason.UNSUPPORTED_CAPABILITY,
            ),
            (("budget", "deadline_exceeded"), ThumbnailFailureReason.TIMEOUT),
            (("budget", "memory_limit"), ThumbnailFailureReason.RESOURCE_LIMIT),
            (("budget", "resource_limit"), ThumbnailFailureReason.RESOURCE_LIMIT),
        ],
    )
    def test_maps_a_native_refusal_to_its_derivative_failure(self, refusal, reason):
        assert canonical_3mf.failure_reason(*refusal) is reason

    def test_raises_on_a_refusal_outside_the_contract(self):
        with pytest.raises(ValueError, match="cancelled/cancelled"):
            canonical_3mf.failure_reason("cancelled", "cancelled")


class TestOutputLimit:
    def test_bounds_a_small_source_by_the_package_overhead(self):
        assert canonical_3mf.output_limit(100) == 800 + 1024 * 1024

    def test_bounds_a_large_source_by_the_ceiling(self):
        assert canonical_3mf.output_limit(10**9) == canonical_3mf.MAX_OUTPUT_BYTES


class TestNative:
    @pytest.fixture(autouse=True)
    def _unloaded(self, monkeypatch):
        monkeypatch.setattr(canonical_3mf, "_module", canonical_3mf._UNLOADED)

    def test_accepts_a_module_speaking_its_contract(self, monkeypatch):
        module = SimpleNamespace(CANONICAL_3MF_ABI=canonical_3mf.ABI)
        monkeypatch.setitem(sys.modules, "printstash_native", module)

        assert canonical_3mf.native() is module

    def test_refuses_a_module_with_another_contract(self, monkeypatch):
        module = SimpleNamespace(CANONICAL_3MF_ABI=canonical_3mf.ABI + 1)
        monkeypatch.setitem(sys.modules, "printstash_native", module)

        assert canonical_3mf.native() is None

    def test_refuses_a_module_without_the_writer(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "printstash_native", SimpleNamespace(ABI=2))

        assert canonical_3mf.available() is False

    def test_reports_a_missing_module_as_unavailable(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "printstash_native", None)

        assert canonical_3mf.available() is False
