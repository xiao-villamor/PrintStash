"""The canonical 3MF worker reports its package or one refusal as a frame."""

from __future__ import annotations

from app.modules.media import canonical_3mf, canonical_3mf_worker
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.stl_isolation import FAILURE_MAGIC
from tests.unit.modules.media._worker_frames import WorkerFrameContract


class TestCanonical3mfWorker(WorkerFrameContract):
    run = staticmethod(canonical_3mf_worker.main)
    owner = canonical_3mf_worker
    attribute = "convert"
    output_name = canonical_3mf.OUTPUT_NAME
    extra = {"source_format": "stl"}

    def failure(self, reason: ThumbnailFailureReason) -> bytes:
        return FAILURE_MAGIC + reason.value.encode("ascii")
