"""Export a Multipart Model as one editable 3MF."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from fastapi.responses import FileResponse
from sqlmodel import Session

from app.core.security import require_user
from app.db.models import User
from app.db.session import get_session
from app.modules.library.multipart_export import downloads, requests
from app.modules.media import canonical_3mf
from app.modules.storage.delivery_contracts import content_disposition
from app.schemas.jobs import JobAccepted
from app.schemas.multipart_exports import (
    ExportLayoutRequest,
    ExportOptionsRead,
    ExportPlanRead,
)

router = APIRouter(tags=["multipart-models"])


@router.get(
    "/multipart-models/{multipart_model_id}/export",
    response_model=ExportOptionsRead,
)
def export_options(
    multipart_model_id: int,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> ExportOptionsRead:
    """The parts this user can export, each with the files to choose from."""
    return requests.options(session, user, multipart_model_id).read()


@router.post(
    "/multipart-models/{multipart_model_id}/export/plan",
    response_model=ExportPlanRead,
)
def plan_export(
    multipart_model_id: int,
    payload: ExportLayoutRequest,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> ExportPlanRead:
    """What fits on the bed, without writing anything."""
    return requests.plan(session, user, multipart_model_id, payload)


@router.post(
    "/multipart-models/{multipart_model_id}/export",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_export(
    multipart_model_id: int,
    payload: ExportLayoutRequest,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> JobAccepted:
    """Write the 3MF in a Job; the same request again returns the same Job."""
    return requests.create(session, user, multipart_model_id, payload)


@router.get("/multipart-exports/{export_id}/file", response_class=FileResponse)
def download_export(
    export_id: str,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> FileResponse:
    """The 3MF of an export, for the user who made it, until it expires."""
    download = downloads.resolve(session, user, export_id)
    return FileResponse(
        download.path,
        media_type=canonical_3mf.MEDIA_TYPE,
        headers={
            "Content-Disposition": content_disposition(download.filename),
            "Cache-Control": "private, no-store",
        },
    )
