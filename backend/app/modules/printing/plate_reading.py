"""Find the plate of a sliced container before its prints are queued."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from sqlmodel import Session

from app.core.errors import ErrorKind, OperationError
from app.db.models import File, FileType
from app.modules.media.sliced_gcode import is_container, selected_plate


@dataclass(frozen=True)
class PlateReading:
    """The plate chosen from one exact Artifact before its prints are queued."""

    file_id: int
    file_hash: str
    plate_index: int | None

    def plate_of(self, artifact: File) -> int | None:
        if self.file_id != artifact.id or self.file_hash != artifact.sha256:
            raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
        return self.plate_index


def _detached_container(session: Session, file_id: int) -> File | None:
    artifact = session.get(File, file_id)
    if (
        artifact is None
        or artifact.deleted_at is not None
        or artifact.file_type != FileType.GCODE
        or not is_container(artifact)
    ):
        return None
    session.expunge(artifact)
    session.rollback()
    return artifact


async def read_plate(
    session: Session, *, file_id: int, plate_index: int | None
) -> PlateReading | None:
    """Open a sliced container off the event loop, without an open transaction.

    ``None`` means there is no container to open, so queueing decides from the
    row alone.
    """
    artifact = _detached_container(session, file_id)
    if artifact is None:
        return None
    return PlateReading(
        file_id,
        artifact.sha256,
        await asyncio.to_thread(selected_plate, artifact, plate_index),
    )


def read_plate_in_job(
    session: Session, *, file_id: int, plate_index: int | None
) -> PlateReading | None:
    """``read_plate`` for a Job step, which already runs on its own thread."""
    artifact = _detached_container(session, file_id)
    if artifact is None:
        return None
    return PlateReading(file_id, artifact.sha256, selected_plate(artifact, plate_index))
