"""Cancelling native mesh work preserves already published metadata."""

import pytest

from scripts.mesh_resource_gate import mesh_cancelled


class TestMeshCancelled:
    @pytest.mark.parametrize("metadata", ["cancelled", "ready"])
    def test_accepts_cancellation_across_metadata_publication(
        self, metadata: str
    ) -> None:
        assert mesh_cancelled(
            [
                {"kind": "metadata", "state": metadata},
                {"kind": "thumbnail", "state": "cancelled"},
                {"kind": "viewer_mesh", "state": "running"},
            ]
        )

    @pytest.mark.parametrize(
        "states",
        [
            {},
            {"metadata": "cancelled"},
            {"thumbnail": "cancelled"},
            {"metadata": "running", "thumbnail": "cancelled"},
            {"metadata": "failed", "thumbnail": "cancelled"},
            {"metadata": "ready", "thumbnail": "ready"},
            {"metadata": "cancelled", "thumbnail": "running"},
        ],
    )
    def test_rejects_incomplete_cancellation(self, states: dict[str, str]) -> None:
        assert not mesh_cancelled(
            [{"kind": kind, "state": state} for kind, state in states.items()]
        )
