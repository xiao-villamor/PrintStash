"""Export a Multipart Model as one editable 3MF, or one per bed."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, status
from fastapi.responses import FileResponse
from sqlmodel import Session

from app.core.security import require_user
from app.db.models import User
from app.db.models.multipart_exports import MAX_EXPORT_BEDS
from app.db.session import get_session
from app.modules.library.multipart_export import downloads, requests
from app.modules.media import arranged_3mf, canonical_3mf
from app.modules.storage.delivery_contracts import content_disposition
from app.schemas.jobs import JobAccepted
from app.schemas.multipart_exports import (
    ExportLayoutRequest,
    ExportOptionsRead,
    ExportPlanRead,
    ExportRequest,
)


def require_writer() -> None:
    if not arranged_3mf.available():
        raise HTTPException(status_code=501, detail="multipart_export_unavailable")


router = APIRouter(tags=["multipart-models"])


@router.get(
    "/multipart-models/{multipart_model_id}/export",
    response_model=ExportOptionsRead,
    dependencies=[Depends(require_writer)],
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
    dependencies=[Depends(require_writer)],
)
def plan_export(
    multipart_model_id: int,
    payload: ExportLayoutRequest,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> ExportPlanRead:
    """How many beds the selection needs, without writing anything."""
    return requests.plan(session, user, multipart_model_id, payload)


@router.post(
    "/multipart-models/{multipart_model_id}/export",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_writer)],
)
def create_export(
    multipart_model_id: int,
    payload: ExportRequest,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> JobAccepted:
    """Write the 3MF in a Job; the same request again returns the same Job."""
    return requests.create(session, user, multipart_model_id, payload)


@router.get(
    "/multipart-exports/{export_id}/files/{number}", response_class=FileResponse
)
def download_export(
    export_id: str,
    number: Annotated[int, Path(ge=1, le=MAX_EXPORT_BEDS)],
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> FileResponse:
    """One file of an export, for the user who made it, until it expires."""
    download = downloads.resolve(session, user, export_id, number)
    return FileResponse(
        download.path,
        media_type=canonical_3mf.MEDIA_TYPE,
        headers={
            "Content-Disposition": content_disposition(download.filename),
            "Cache-Control": "private, no-store",
        },
    )
