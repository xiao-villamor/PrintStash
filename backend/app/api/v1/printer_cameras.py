"""Authorized per-printer camera management and private media responses."""

from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from sqlmodel import Session

from app.core.config import settings
from app.core.security import (
    McpPrinterOperation,
    allow_mcp_printer_operation,
    require_auth,
    require_user,
)
from app.db.models import User
from app.db.session import get_session
from app.modules.printing import cameras
from app.modules.printing.camera_media.capture import CameraCapture, CaptureTarget
from app.modules.printing.camera_media.frames import MJPEG_TYPE, Frame
from app.modules.printing.camera_media.network import CameraUnavailable
from app.schemas.printer_cameras import (
    AdvertisedCamera,
    CameraCatalog,
    CameraCreate,
    CameraPermissionRead,
    CameraPermissionWrite,
    CameraRead,
    CameraSourceInput,
    CameraUpdate,
    FinishPhotoSetting,
)

router = APIRouter(tags=["printer cameras"])
base = "/printers/{printer_id}/cameras"
permissions = "/printers/{printer_id}/camera-permissions"
UserDep = Annotated[User, Depends(require_user)]
SessionDep = Annotated[Session, Depends(get_session)]
Writes = [Depends(require_auth)]
MEDIA_HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
}


def _capture_runtime(request: Request) -> CameraCapture:
    return request.app.state.camera_capture


CaptureDep = Annotated[CameraCapture, Depends(_capture_runtime)]


@router.get("/printer-camera-access")
def camera_printer_ids(user: UserDep, session: SessionDep) -> list[int]:
    return cameras.visible_camera_printers(session, user)


@router.get(base)
@allow_mcp_printer_operation(McpPrinterOperation.CAMERA)
def printer_cameras(
    printer_id: int, user: UserDep, session: SessionDep
) -> CameraCatalog:
    return cameras.catalog(session, user, printer_id)


@router.get(f"{base}/advertised")
async def advertised_sources(
    printer_id: int, user: UserDep, session: SessionDep
) -> list[AdvertisedCamera]:
    try:
        return await cameras.advertise(session, user, printer_id)
    except CameraUnavailable as exc:
        raise HTTPException(502, str(exc)) from None


@router.post(base, status_code=201, dependencies=Writes)
async def add_camera(
    printer_id: int, payload: CameraCreate, user: UserDep, session: SessionDep
) -> CameraRead:
    try:
        source, printer_version = await cameras.prepare_source(
            session, user, printer_id, payload
        )
    except CameraUnavailable as exc:
        raise HTTPException(502, str(exc)) from None
    return cameras.create(session, user, printer_id, payload, source, printer_version)


@router.put(
    f"{base}/finish-photo",
    status_code=204,
    dependencies=Writes,
    summary="Choose whether prints on this printer end with a photo",
)
def set_finish_photo(
    printer_id: int, payload: FinishPhotoSetting, user: UserDep, session: SessionDep
) -> Response:
    cameras.set_photo_on_finish(session, user, printer_id, payload.enabled)
    return Response(status_code=204)


@router.patch(f"{base}/{{camera_id}}", dependencies=Writes)
def edit_camera(
    printer_id: int,
    camera_id: UUID,
    payload: CameraUpdate,
    user: UserDep,
    session: SessionDep,
) -> CameraRead:
    return cameras.edit(session, user, printer_id, camera_id, payload)


@router.delete(f"{base}/{{camera_id}}", status_code=204, dependencies=Writes)
def remove_camera(
    printer_id: int, camera_id: UUID, user: UserDep, session: SessionDep
) -> Response:
    cameras.remove(session, user, printer_id, camera_id)
    return Response(status_code=204)


async def _frame_response(
    capture: CameraCapture, target: CaptureTarget, *, fresh: bool = False
) -> Response:
    try:
        frame: Frame = await capture.frame(target, fresh=fresh)
    except CameraUnavailable as exc:
        status = 503 if str(exc) == "camera_busy" else 502
        raise HTTPException(status, str(exc), headers=MEDIA_HEADERS) from None
    return Response(
        frame.data,
        media_type=frame.media_type,
        headers={**MEDIA_HEADERS, "X-Captured-At": f"{frame.captured_at.isoformat()}"},
    )


@router.post(f"{base}/test", dependencies=Writes, response_class=Response)
async def test_draft_camera(
    printer_id: int,
    payload: CameraSourceInput,
    user: UserDep,
    session: SessionDep,
    capture: CaptureDep,
) -> Response:
    try:
        source, _ = await cameras.prepare_source(session, user, printer_id, payload)
    except CameraUnavailable as exc:
        raise HTTPException(502, str(exc), headers=MEDIA_HEADERS) from None
    session.rollback()
    target = CaptureTarget(
        printer_id,
        uuid4(),
        uuid4(),
        0,
        source,
        settings.camera_allowed_networks,
        settings.camera_gateway_url,
    )
    return await _frame_response(capture, target, fresh=True)


@router.post(f"{base}/{{camera_id}}/test", dependencies=Writes, response_class=Response)
async def test_saved_camera(
    printer_id: int,
    camera_id: UUID,
    user: UserDep,
    session: SessionDep,
    capture: CaptureDep,
) -> Response:
    target = cameras.capture_target(session, user, printer_id, camera_id, test=True)
    return await _frame_response(capture, target, fresh=True)


@router.get(f"{base}/{{camera_id}}/snapshot", response_class=Response)
@allow_mcp_printer_operation(McpPrinterOperation.CAMERA)
async def camera_snapshot(
    printer_id: int,
    camera_id: UUID,
    user: UserDep,
    session: SessionDep,
    capture: CaptureDep,
) -> Response:
    target = cameras.capture_target(session, user, printer_id, camera_id)
    return await _frame_response(capture, target)


@router.get(f"{base}/{{camera_id}}/live", response_class=StreamingResponse)
async def camera_live(
    printer_id: int,
    camera_id: UUID,
    user: UserDep,
    session: SessionDep,
    capture: CaptureDep,
) -> StreamingResponse:
    target = cameras.capture_target(session, user, printer_id, camera_id)
    if not target.source.can_live:
        raise HTTPException(409, "camera_live_unavailable", headers=MEDIA_HEADERS)
    return StreamingResponse(
        capture.stream(target),
        media_type=MJPEG_TYPE,
        headers={**MEDIA_HEADERS, "X-Accel-Buffering": "no"},
    )


@router.get(permissions)
def camera_permissions(
    printer_id: int, user: UserDep, session: SessionDep
) -> list[CameraPermissionRead]:
    return cameras.list_permissions(session, user, printer_id)


@router.put(f"{permissions}/{{user_id}}", status_code=204, dependencies=Writes)
def grant_camera_permission(
    printer_id: int,
    user_id: int,
    payload: CameraPermissionWrite,
    user: UserDep,
    session: SessionDep,
) -> Response:
    cameras.set_permission(session, user, printer_id, user_id, payload.role)
    return Response(status_code=204)


@router.delete(f"{permissions}/{{user_id}}", status_code=204, dependencies=Writes)
def revoke_camera_permission(
    printer_id: int, user_id: int, user: UserDep, session: SessionDep
) -> Response:
    cameras.set_permission(session, user, printer_id, user_id, None)
    return Response(status_code=204)
