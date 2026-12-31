"""Manage the recording of a completed Bambu print."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.core.errors import ErrorKind, OperationError
from app.core.security import require_user
from app.db.models import PrintTimelapse, User
from app.db.session import get_session
from app.modules.printing import timelapses
from app.modules.storage.delivery_contracts import content_disposition
from app.modules.storage.storage_backend.runtime import get_backend

router = APIRouter(
    prefix="/printers/{printer_id}/jobs/{job_id}/timelapse", tags=["printers"]
)
UserDep = Annotated[User, Depends(require_user)]
SessionDep = Annotated[Session, Depends(get_session)]


class Selection(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    size_bytes: int = Field(gt=0)
    delete_etag: str = Field(pattern='^"[a-f0-9]{64}"$')


class Recording(BaseModel):
    token: str
    name: str
    state: Literal["saving", "ready", "failed"]


def _read(video: PrintTimelapse) -> Recording:
    return Recording(
        token=video.token,
        name=video.name,
        state="ready" if video.sha256 else "failed" if video.failed else "saving",
    )


@router.get("", summary="Check the recording for a print attempt")
def recording(
    printer_id: int, job_id: int, session: SessionDep, user: UserDep
) -> Recording | None:
    timelapses.authorize(session, user, printer_id, job_id)
    video = session.get(PrintTimelapse, job_id)
    return _read(video) if video else None


@router.post("", status_code=202, summary="Save a selected memory card recording")
def select_recording(
    printer_id: int,
    job_id: int,
    selection: Selection,
    session: SessionDep,
    user: UserDep,
) -> Recording:
    timelapses.authorize(session, user, printer_id, job_id)
    assert user.id is not None
    video = PrintTimelapse(
        job_id=job_id,
        requested_by=user.id,
        name=selection.name,
        size_bytes=selection.size_bytes,
        card_etag=selection.delete_etag,
    )
    receipt = _read(video)
    timelapses.attach(session, video)
    return receipt


@router.delete(
    "/{token}", status_code=204, summary="Remove the saved copy of a recording"
)
def remove_recording(
    printer_id: int, job_id: int, token: str, session: SessionDep, user: UserDep
) -> None:
    timelapses.authorize(session, user, printer_id, job_id)
    timelapses.remove(session, job_id, token)


@router.get(
    "/{token}", summary="Download the saved recording", response_class=StreamingResponse
)
def download_recording(
    printer_id: int, job_id: int, token: str, session: SessionDep, user: UserDep
) -> StreamingResponse:
    timelapses.authorize(session, user, printer_id, job_id)
    video = session.get(PrintTimelapse, job_id)
    if not video or video.token != token or not video.sha256:
        raise OperationError("timelapse_not_found", kind=ErrorKind.NOT_FOUND)
    backend = get_backend()
    headers = {
        "Content-Disposition": content_disposition(video.name),
        "Content-Length": str(video.size_bytes),
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    }
    session.close()
    return StreamingResponse(
        backend.stream_chunks(backend.print_photo_key(job_id, token)),
        media_type="application/octet-stream",
        headers=headers,
    )
