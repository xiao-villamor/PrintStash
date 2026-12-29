"""Photograph a printer for background work, which acts for no user."""

import asyncio

from app.db.session import get_session_factory
from app.modules.printing import cameras
from app.modules.printing.camera_media.capture import (
    PROCESS_SLOTS,
    CameraCapture,
    CaptureTarget,
)
from app.modules.printing.camera_media.frames import Frame

_capture = CameraCapture(PROCESS_SLOTS, stream_suffix="-job")


def _primary_target(printer_id: int) -> CaptureTarget | None:
    with get_session_factory().scoped_session() as session:
        return cameras.primary_capture_target(session, printer_id)


async def capture_primary_frame(printer_id: int) -> Frame | None:
    """One new frame from the printer's primary camera, else its first enabled one.

    ``None`` means the printer has no enabled camera. Raises
    ``CameraUnavailable`` when it has one that did not answer.
    """
    target = await asyncio.to_thread(_primary_target, printer_id)
    if target is None:
        return None
    return await _capture.frame(target, fresh=True)
