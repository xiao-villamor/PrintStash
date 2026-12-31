"""The slicer project kept with a sliced Revision, and the plate it came from."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, UploadFile
from fastapi import File as UploadFileParam
from sqlmodel import Session

from app.api.artifact_responses import serve_stored_file
from app.api.command_actor import (
    CommandActor,
    command_session,
    require_command_writer,
)
from app.api.command_execution import bounded_command
from app.api.upload_intake import stage_upload
from app.core.security import ApiKeyOperation, allow_scoped_api_key, require_user
from app.db.models import CollectionRole, User
from app.db.session import get_session
from app.modules.library import revision_projects
from app.modules.library.model_views import plate_history
from app.modules.storage.storage_backend.runtime import get_backend
from app.schemas.plate_history import PlateHistoryRead
from app.schemas.revision_projects import RevisionProjectRead

router = APIRouter(tags=["revision projects"])
UserDep = Annotated[User, Depends(require_user)]
SessionDep = Annotated[Session, Depends(get_session)]

MOST_PARTS = 20
_PROJECT_TYPE = "model/3mf"


@router.get(
    "/plate-history",
    response_model=PlateHistoryRead,
    summary="What is known about the parts on a slicer's plate",
    description=(
        "Names the Model each part came from, its most useful Revisions and how "
        "their prints ended. A part is a source file by id, or by its exact file "
        "name when the slicer opened it from somewhere else. Several Models with "
        "the same file name are `ambiguous`. Print results are for administrators."
    ),
)
@allow_scoped_api_key(ApiKeyOperation.READ)
def read_plate_history(
    user: UserDep,
    session: SessionDep,
    file_id: Annotated[list[int] | None, Query(max_length=MOST_PARTS)] = None,
    name: Annotated[
        list[Annotated[str, Query(min_length=1, max_length=512)]] | None,
        Query(max_length=MOST_PARTS),
    ] = None,
) -> PlateHistoryRead:
    return plate_history.plate_history(
        session, user, file_ids=file_id or [], names=name or []
    )


@router.put(
    "/files/{file_id}/project",
    response_model=RevisionProjectRead,
    summary="Keep the slicer project of a sliced Revision",
    description=(
        "Stores the 3MF project a Revision was sliced from. The first project "
        "stays: sending another answers with the one that was kept."
    ),
    responses={
        422: {"description": "The file is not a 3MF project, or the target no G-code"}
    },
)
@bounded_command
@allow_scoped_api_key(ApiKeyOperation.UPLOAD)
def keep_project(
    file_id: int,
    file: UploadFile = UploadFileParam(..., description="The .3mf project"),
    actor: CommandActor = Depends(require_command_writer),
) -> RevisionProjectRead:
    with command_session(actor) as (session, user):
        revision_projects.revision_for(session, user, file_id, CollectionRole.EDIT)
        staged, _size, sha256 = stage_upload(file, ".3mf")
        try:
            kept = revision_projects.store(session, file_id, staged, sha256=sha256)
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        return RevisionProjectRead.model_validate(kept)


@router.get(
    "/files/{file_id}/project",
    response_class=Response,
    summary="Download the slicer project of a sliced Revision",
    responses={
        200: {"content": {_PROJECT_TYPE: {}}},
        410: {"description": "The project is missing from storage"},
    },
)
@allow_scoped_api_key(ApiKeyOperation.READ)
def download_project(file_id: int, user: UserDep, session: SessionDep) -> Response:
    revision = revision_projects.revision_for(
        session, user, file_id, CollectionRole.VIEW
    )
    key = revision_projects.storage_key(revision_projects.get(session, file_id))
    if not get_backend().exists(key):
        raise HTTPException(status_code=410, detail="file_blob_missing")
    return serve_stored_file(
        key,
        revision_projects.download_name(revision),
        _PROJECT_TYPE,
        headers={"X-Content-Type-Options": "nosniff"},
    )
