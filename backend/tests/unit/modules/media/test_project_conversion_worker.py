"""The slicer project worker reports its package or one refusal as a frame."""

from __future__ import annotations

from app.modules.media import project_conversion, project_conversion_worker
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from tests.unit.modules.media._worker_frames import WorkerFrameContract


class TestProjectConversionWorker(WorkerFrameContract):
    run = staticmethod(project_conversion_worker.main)
    owner = project_conversion
    attribute = "write"
    output_name = project_conversion.OUTPUT_NAME
    extra = {"slicer": "bambu_studio"}

    def failure(self, reason: ThumbnailFailureReason) -> bytes:
        return project_conversion.encode_failure(reason)
