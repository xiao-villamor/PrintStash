"""The adapter between the native canonical 3MF writer and derivative failures."""

from __future__ import annotations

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
