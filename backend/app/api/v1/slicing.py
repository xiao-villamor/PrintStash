"""Private slice drafts, explicit Revision publication and provider discovery."""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Path, Query, UploadFile, status
from fastapi.responses import Response
from sqlmodel import Session

from app.api.artifact_responses import render_delivery
from app.api.command_actor import (
    CommandActor,
    command_session,
    require_command_user,
    require_command_writer,
)
from app.api.command_execution import bounded_command
from app.core.errors import ErrorKind, OperationError
from app.core.security import (
    McpPrinterOperation,
    allow_mcp_library_read,
    allow_mcp_upload,
    delegated_mcp_identity,
    require_user,
)
from app.db.models import User
from app.db.session import get_session
from app.modules.slicing import (
    access,
    admission,
    browser_runtime,
    configuration,
    downloads,
    engines,
    projects,
    revisions,
    service,
    staging,
)
from app.modules.storage.artifact_delivery import PRIVATE_NO_STORE, DeliveryPlan
from app.modules.storage.delivery_contracts import content_disposition
from app.schemas.slicing import (
    MAX_OBJECTS,
    Identifier,
    ProjectIdentity,
    SaveSlice,
    SliceComparison,
    SliceHistoryPage,
    SliceInput,
    SliceStatus,
    SliceValidation,
    SlicingEngines,
    SlicingProfiles,
    StagedSource,
    SubmitSlice,
)

router = APIRouter(prefix="/slicing", tags=["slicing"])
Reader = Annotated[CommandActor, Depends(require_command_user)]
Writer = Annotated[CommandActor, Depends(require_command_writer)]
UserDep = Annotated[User, Depends(require_user)]
SessionDep = Annotated[Session, Depends(get_session)]


def _download(
    stream: downloads.Download | tuple[projects.ProjectStream, int],
    filename: str,
    media_type: str,
) -> Response:
    chunks, size = stream
    return render_delivery(
        DeliveryPlan(
            status=200,
            media_type=media_type,
            headers={
                "Cache-Control": PRIVATE_NO_STORE,
                "Content-Length": str(size),
                "Content-Disposition": content_disposition(filename),
                "X-Content-Type-Options": "nosniff",
            },
            chunks=chunks,
            close=chunks.close,
        )
    )


def _inventory_allowed() -> bool:
    identity = delegated_mcp_identity.get()
    return identity is None or McpPrinterOperation.READ in identity.printer_operations


def _check_inventory(item: SliceInput) -> None:
    config = item.configuration
    if (
        config.printer_id is not None
        or config.filament_profile_id is not None
        or any(slot.supply is not None for slot in config.filaments)
    ) and not _inventory_allowed():
        raise OperationError("mcp_permission_denied", kind=ErrorKind.FORBIDDEN)


@router.get("/engines")
@allow_mcp_library_read
@bounded_command
def list_slicing_engines(actor: Reader) -> SlicingEngines:
    return engines.discover()


@router.get("/profiles")
@allow_mcp_library_read
@bounded_command
def list_slicing_profiles(engine_id: Identifier, actor: Reader) -> SlicingProfiles:
    catalog = engines.catalog(engine_id, display=True)
    with command_session(actor) as (session, user):
        return configuration.profiles(
            session, user, catalog, include_printers=_inventory_allowed()
        )


@router.get("/browser/runtime/{name}", response_class=Response)
@bounded_command
def browser_slicing_asset(name: Identifier, actor: Reader) -> Response:
    content, media_type = browser_runtime.read_asset(name)
    return Response(
        content,
        media_type=media_type,
        headers={
            "Cache-Control": PRIVATE_NO_STORE,
            "X-Content-Type-Options": "nosniff",
            "Cross-Origin-Resource-Policy": "same-origin",
        },
    )


@router.post("/browser/requests", status_code=status.HTTP_202_ACCEPTED)
@bounded_command
def verify_browser_slice(
    delivery: Annotated[str, Form(min_length=1, max_length=1024**2)],
    file: UploadFile,
    actor: Writer,
) -> SliceStatus:
    with command_session(actor) as (session, user):
        return admission.accept_browser(session, user, delivery, file.file)


@router.get("/project")
@allow_mcp_library_read
@bounded_command
def inspect_slicing_project(
    artifact: Annotated[ProjectIdentity, Query()], actor: Reader
) -> projects.ProjectDescription:
    with command_session(actor) as (session, user):
        return projects.describe(session, user, artifact)


@router.get("/project/geometry", response_class=Response)
@bounded_command
def read_project_geometry(
    artifact: Annotated[ProjectIdentity, Query()], actor: Reader
) -> Response:
    with command_session(actor) as (session, user):
        return _download(
            projects.geometry(session, user, artifact),
            "project.bin",
            "application/octet-stream",
        )


@router.post("/sources", status_code=status.HTTP_201_CREATED)
@bounded_command
def stage_slice_source(
    model_id: Annotated[int, Form(gt=0)], file: UploadFile, actor: Writer
) -> StagedSource:
    engines.require_enabled()
    with command_session(actor) as (session, user):
        access.model(session, user, model_id)
        session.expunge(user)
    return staging.stage(user, file.filename or "", file.file)


@router.post("/validate")
@allow_mcp_upload
@bounded_command
def validate_slice_configuration(payload: SliceInput, actor: Writer) -> SliceValidation:
    _check_inventory(payload)
    with command_session(actor) as (session, user):
        return admission.validate(session, user, payload)


@router.post("/requests", status_code=status.HTTP_202_ACCEPTED)
@allow_mcp_upload
@bounded_command
def slice_model(payload: SubmitSlice, actor: Writer) -> SliceStatus:
    _check_inventory(payload.input)
    with command_session(actor) as (session, user):
        return admission.submit(session, user, payload)


@router.get("/requests")
def list_slices(
    model_id: Annotated[int, Query(gt=0)],
    session: SessionDep,
    user: UserDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before: Identifier | None = None,
) -> SliceHistoryPage:
    return service.list_for_model(session, user, model_id, limit, before=before)


@router.get("/requests/{slice_id}")
@allow_mcp_library_read
def get_slice_status(
    slice_id: Identifier, session: SessionDep, user: UserDep
) -> SliceStatus:
    result = service.get(session, user, slice_id)
    _check_inventory(result.plan)
    return result


@router.post("/requests/{slice_id}/cancel")
@allow_mcp_upload
@bounded_command
def cancel_slice(slice_id: Identifier, actor: Writer) -> SliceStatus:
    with command_session(actor) as (session, user):
        if not _inventory_allowed():
            _check_inventory(service.get(session, user, slice_id).plan)
        return service.cancel(session, user, slice_id)


@router.post("/requests/{slice_id}/save")
@bounded_command
def save_slice(slice_id: Identifier, payload: SaveSlice, actor: Writer) -> SliceStatus:
    with command_session(actor) as (session, user):
        return revisions.save(session, user, slice_id, payload.revision_label)


@router.get("/requests/{slice_id}/gcode", response_class=Response)
def slice_gcode(slice_id: Identifier, session: SessionDep, user: UserDep) -> Response:
    return _download(
        service.open_download(session, user, slice_id),
        f"plate-{slice_id}.gcode",
        "application/octet-stream",
    )


@router.get("/requests/{slice_id}/sources/{index}", response_class=Response)
def slice_source(
    slice_id: Identifier,
    index: Annotated[int, Path(ge=1, lt=MAX_OBJECTS)],
    session: SessionDep,
    user: UserDep,
) -> Response:
    current = service.get(session, user, slice_id)
    extras = current.plan.extras
    if index > len(extras):
        raise OperationError("slicing_invalid_source", kind=ErrorKind.NOT_FOUND)
    source = extras[index - 1]
    return _download(
        staging.open_source(user, source, active_job_id=current.job_id),
        source.filename,
        "model/stl",
    )


@router.get("/compare")
@allow_mcp_library_read
def compare_slices(
    left: Identifier, right: Identifier, session: SessionDep, user: UserDep
) -> SliceComparison:
    result = service.compare(session, user, left, right)
    _check_inventory(result.left.plan)
    _check_inventory(result.right.plan)
    return result
