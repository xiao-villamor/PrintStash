"""Persistence, authority, and configuration for per-printer cameras."""

import asyncio
import json
from urllib.parse import urljoin, urlsplit
from uuid import UUID, uuid4

import httpx
from printstash_core.networking.url_safety import UnsafeUrlError, normalize_http_url
from printstash_core.printers.bambu_families import BuiltInCamera, family_of
from pydantic import BaseModel, ValidationError
from sqlalchemy import update
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import (
    Printer,
    PrinterCamera,
    PrinterCameraPermission,
    PrinterProvider,
    User,
)
from app.db.models.cameras import (
    CameraHardware,
    CameraHttpAuth,
    CameraKind,
    CameraRole,
    CameraTranscode,
)
from app.db.scopes import live
from app.db.transactions import begin_write
from app.modules.identity.printer_rbac import accessible_printer_ids
from app.modules.printing.camera_media.capture import CaptureTarget
from app.modules.printing.camera_media.network import (
    DIRECT_CAMERA_TIMEOUT,
    CameraUnavailable,
    bounded_body,
    camera_client,
    camera_target,
)
from app.modules.printing.camera_media.sources import CameraSource, split_gateway_source
from app.modules.printing.failure_alerts.defaults import watch_printers_with_cameras
from app.schemas.printer_cameras import (
    AdvertisedCamera,
    CameraCatalog,
    CameraCreate,
    CameraCredential,
    CameraPermissionRead,
    CameraRead,
    CameraSourceInput,
    CameraUpdate,
)

SOURCE_FIELDS = frozenset({"url", "credential", "transcode", "hardware"})


def _error(code: str, kind: ErrorKind) -> OperationError:
    return OperationError(code, kind=kind)


def _require_superuser(user: User) -> None:
    if not user.is_superuser:
        raise _error("admin_required", ErrorKind.FORBIDDEN)


def _printer(session: Session, printer_id: int, *, write: bool = False) -> Printer:
    statement = select(Printer).where(Printer.id == printer_id, live(Printer))
    if write:
        begin_write(session, immediate=True)
        statement = statement.with_for_update(of=Printer)
    printer = session.exec(statement).first()
    if printer is None:
        raise _error("printer_not_found", ErrorKind.NOT_FOUND)
    return printer


def _role(
    session: Session, user: User, printer_id: int, *, manage: bool = False
) -> CameraRole:
    if user.is_superuser:
        return CameraRole.MANAGE
    permission = session.get(PrinterCameraPermission, (printer_id, user.id))
    if permission is None or (manage and permission.role != CameraRole.MANAGE):
        raise _error("camera_permission_denied", ErrorKind.FORBIDDEN)
    return permission.role


def _camera(session: Session, printer_id: int, camera_id: UUID) -> PrinterCamera:
    camera = session.get(PrinterCamera, camera_id)
    if camera is None or camera.printer_id != printer_id:
        raise _error("camera_not_found", ErrorKind.NOT_FOUND)
    return camera


def _read(camera: PrinterCamera, printer: Printer) -> CameraRead:
    return CameraRead(
        id=camera.id,
        name=camera.name,
        kind=camera.kind,
        enabled=camera.enabled,
        is_primary=camera.is_primary,
        has_credential=camera.credential is not None,
        can_live=_streams_live(camera, printer),
        transcode=camera.transcode,
        hardware=camera.hardware,
        updated_at=camera.updated_at,
    )


def catalog(session: Session, user: User, printer_id: int) -> CameraCatalog:
    printer = _printer(session, printer_id)
    role = _role(session, user, printer_id)
    query = select(PrinterCamera).where(PrinterCamera.printer_id == printer_id)
    if role == CameraRole.VIEW:
        query = query.where(col(PrinterCamera.enabled).is_(True))
    rows = session.exec(
        query.order_by(
            col(PrinterCamera.is_primary).desc(),
            PrinterCamera.name,
            col(PrinterCamera.id),
        )
    ).all()
    return CameraCatalog(
        role=role,
        printer_name=printer.name,
        can_configure_source=user.is_superuser,
        gateway_configured=bool(settings.camera_gateway_url),
        chamber_available=_can_show_built_in_camera(printer),
        sources_enabled=bool(settings.camera_allowed_networks.strip()),
        photo_on_finish=printer.photo_on_finish,
        cameras=[_read(row, printer) for row in rows],
    )


def visible_camera_printers(session: Session, user: User) -> list[int]:
    """Fleet discovery follows printer visibility as well as camera authority."""
    visible = accessible_printer_ids(session, user)
    if not visible:
        return []
    query = select(PrinterCamera.printer_id).where(
        col(PrinterCamera.printer_id).in_(visible), col(PrinterCamera.enabled).is_(True)
    )
    if not user.is_superuser:
        grants = select(PrinterCameraPermission.printer_id).where(
            PrinterCameraPermission.user_id == user.id
        )
        query = query.where(col(PrinterCamera.printer_id).in_(grants))
    return list(
        session.exec(query.distinct().order_by(col(PrinterCamera.printer_id))).all()
    )


def _credential_value(credential: CameraCredential | None) -> str | None:
    if credential is None:
        return None
    return json.dumps(
        [
            credential.mode,
            credential.username.get_secret_value(),
            credential.password.get_secret_value(),
        ]
    )


def _normalize_direct_url(url: str) -> str:
    try:
        # HTTP credentials have a separate explicit Basic/Digest field.
        normalized = normalize_http_url(url)
        if urlsplit(normalized).fragment:
            raise ValueError
        return normalized
    except ValueError, UnsafeUrlError:
        raise _error("camera_invalid_source", ErrorKind.INVALID) from None


def _validate_source(source: CameraSource) -> CameraSource:
    if source.kind == CameraKind.BAMBU_CHAMBER:
        return source
    if source.kind == CameraKind.GATEWAY:
        if not settings.camera_gateway_url:
            raise _error("camera_gateway_unconfigured", ErrorKind.INVALID)
        try:
            assert source.url is not None
            _, url = split_gateway_source(source.url)
            if source.credential is not None:
                mode, *_ = json.loads(source.credential)
                if (
                    mode != CameraHttpAuth.BASIC
                    or urlsplit(url).scheme not in {"http", "https"}
                    or urlsplit(url).username is not None
                ):
                    raise ValueError
        except AssertionError, ValueError:
            raise _error("camera_invalid_source", ErrorKind.INVALID) from None
        if (
            source.transcode == CameraTranscode.NONE
            and source.hardware != CameraHardware.NONE
        ):
            raise _error("camera_invalid_transcode", ErrorKind.INVALID)
    elif (
        source.transcode != CameraTranscode.NONE
        or source.hardware != CameraHardware.NONE
    ):
        raise _error("camera_invalid_transcode", ErrorKind.INVALID)
    return source


class _Webcam(BaseModel):
    uid: str
    name: str
    enabled: bool = True
    snapshot_url: str = ""
    stream_url: str = ""


class _WebcamList(BaseModel):
    webcams: list[_Webcam]


async def _webcams(url: str, api_key: str | None) -> list[_Webcam]:
    try:
        async with asyncio.timeout(DIRECT_CAMERA_TIMEOUT):
            target = await camera_target(
                url.rstrip("/") + "/server/webcams/list",
                settings.camera_allowed_networks,
            )
            # The provider key is sent only to its own webcams-list API. Imported
            # snapshot and stream URLs are always fetched with camera credentials.
            async with (
                camera_client(target) as client,
                client.stream(
                    "GET",
                    target.url,
                    headers={"X-Api-Key": api_key} if api_key else None,
                ) as response,
            ):
                body = await bounded_body(response, 256 * 1024)
        envelope = json.loads(body)
        result = _WebcamList.model_validate(envelope["result"])
        return [
            entry
            for entry in result.webcams
            if entry.enabled and (entry.snapshot_url or entry.stream_url)
        ]
    except (
        httpx.HTTPError,
        TimeoutError,
        ValueError,
        KeyError,
        TypeError,
        ValidationError,
    ):
        raise CameraUnavailable("camera_webcams_unavailable") from None


def _moonraker_connection(printer: Printer) -> tuple[str, str | None]:
    if printer.provider != PrinterProvider.MOONRAKER or not printer.moonraker_url:
        raise _error("camera_moonraker_required", ErrorKind.INVALID)
    return printer.moonraker_url, printer.api_key


async def advertise(
    session: Session, user: User, printer_id: int
) -> list[AdvertisedCamera]:
    _require_superuser(user)
    connection = _moonraker_connection(_printer(session, printer_id))
    session.rollback()
    return [
        AdvertisedCamera(id=entry.uid, name=entry.name)
        for entry in await _webcams(*connection)
    ]


async def prepare_source(
    session: Session, user: User, printer_id: int, payload: CameraSourceInput
) -> tuple[CameraSource, int]:
    _require_superuser(user)
    printer = _printer(session, printer_id)
    edit_version = printer.edit_version
    credential = _credential_value(payload.credential)
    url = payload.url.get_secret_value() if payload.url is not None else None
    if payload.kind == CameraKind.BAMBU_CHAMBER:
        if url is not None or credential is not None or payload.webcam_id is not None:
            raise _error("camera_invalid_source", ErrorKind.INVALID)
        if (
            payload.transcode != CameraTranscode.NONE
            or payload.hardware != CameraHardware.NONE
        ):
            raise _error("camera_invalid_transcode", ErrorKind.INVALID)
        source = _chamber_source(printer)
    elif payload.kind == CameraKind.MOONRAKER_WEBCAM:
        if payload.webcam_id is None or url is not None:
            raise _error("camera_webcam_required", ErrorKind.INVALID)
        connection = _moonraker_connection(printer)
        session.rollback()
        webcam = next(
            (
                entry
                for entry in await _webcams(*connection)
                if entry.uid == payload.webcam_id
            ),
            None,
        )
        if webcam is None:
            raise _error("camera_webcam_not_found", ErrorKind.NOT_FOUND)
        base = connection[0].rstrip("/") + "/"
        source = CameraSource(
            payload.kind,
            url=_normalize_direct_url(urljoin(base, webcam.snapshot_url))
            if webcam.snapshot_url
            else None,
            stream_url=_normalize_direct_url(urljoin(base, webcam.stream_url))
            if webcam.stream_url
            else None,
            credential=credential,
            transcode=payload.transcode,
            hardware=payload.hardware,
        )
    else:
        if url is None or payload.webcam_id is not None:
            raise _error("camera_source_required", ErrorKind.INVALID)
        source = CameraSource(
            payload.kind,
            url=url
            if payload.kind == CameraKind.GATEWAY
            else _normalize_direct_url(url),
            credential=credential,
            transcode=payload.transcode,
            hardware=payload.hardware,
        )
    return _validate_source(source), edit_version


def _built_in_camera(printer: Printer) -> BuiltInCamera | None:
    """The camera inside the printer. An unlisted model may serve chamber images."""
    if printer.provider != PrinterProvider.BAMBU_LAN:
        return None
    family = family_of(printer.bambu_serial or "")
    return BuiltInCamera.CHAMBER_JPEG if family is None else family.camera


def _can_show_built_in_camera(printer: Printer) -> bool:
    match _built_in_camera(printer):
        case BuiltInCamera.CHAMBER_JPEG:
            return True
        case BuiltInCamera.RTSP:
            return bool(settings.camera_gateway_url)
        case None:
            return False


def _streams_live(camera: PrinterCamera, printer: Printer) -> bool:
    if camera.kind == CameraKind.BAMBU_CHAMBER:
        return _built_in_camera(printer) is BuiltInCamera.RTSP
    return _stored_source(camera).can_live


def _chamber_source(printer: Printer) -> CameraSource:
    """Address the built-in camera with the saved connection, never stored apart."""
    if (
        printer.provider != PrinterProvider.BAMBU_LAN
        or not printer.bambu_host
        or not printer.bambu_serial
        or not printer.bambu_access_code
    ):
        raise _error("camera_bambu_required", ErrorKind.INVALID)
    host = printer.bambu_host
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if _built_in_camera(printer) is BuiltInCamera.RTSP:
        if not settings.camera_gateway_url:
            raise _error("camera_gateway_unconfigured", ErrorKind.INVALID)
        return CameraSource(
            CameraKind.BAMBU_CHAMBER,
            url=f"rtspx://{host}:322/streaming/live/1",
            credential=json.dumps(
                [CameraHttpAuth.BASIC, "bblp", printer.bambu_access_code]
            ),
            transcode=CameraTranscode.MJPEG,
        )
    return CameraSource(
        CameraKind.BAMBU_CHAMBER,
        url=f"https://{host}:6000",
        credential=printer.bambu_access_code,
        serial=printer.bambu_serial,
    )


def _stored_source(camera: PrinterCamera) -> CameraSource:
    return CameraSource(
        camera.kind,
        url=camera.url,
        stream_url=camera.stream_url,
        credential=camera.credential,
        transcode=camera.transcode,
        hardware=camera.hardware,
    )


def _set_primary(session: Session, camera: PrinterCamera, primary: bool) -> None:
    if primary and not camera.enabled:
        raise _error("camera_primary_disabled", ErrorKind.INVALID)
    if primary:
        # Clear the old row before setting the new one. The printer write lock
        # serializes this transition and the partial index protects all writers.
        session.execute(
            update(PrinterCamera)
            .where(
                col(PrinterCamera.printer_id) == camera.printer_id,
                col(PrinterCamera.id) != camera.id,
                col(PrinterCamera.is_primary).is_(True),
            )
            .values(is_primary=False)
        )
    camera.is_primary = primary


def create(
    session: Session,
    user: User,
    printer_id: int,
    payload: CameraCreate,
    source: CameraSource,
    printer_version: int,
) -> CameraRead:
    _require_superuser(user)
    printer = _printer(session, printer_id, write=True)
    if printer.edit_version != printer_version:
        raise _error("camera_printer_config_changed", ErrorKind.CONFLICT)
    connection_from_printer = source.kind == CameraKind.BAMBU_CHAMBER
    camera = PrinterCamera(
        printer_id=printer_id,
        name=payload.name,
        kind=source.kind,
        url=None if connection_from_printer else source.url,
        stream_url=source.stream_url,
        credential=None if connection_from_printer else source.credential,
        transcode=payload.transcode,
        hardware=payload.hardware,
        enabled=payload.enabled,
        created_by=user.id,
        updated_by=user.id,
    )
    _set_primary(session, camera, payload.is_primary)
    session.add(camera)
    result = _read(camera, printer)
    watch_printers_with_cameras(session, user.id)
    session.commit()
    return result


def edit(
    session: Session,
    user: User,
    printer_id: int,
    camera_id: UUID,
    payload: CameraUpdate,
) -> CameraRead:
    printer = _printer(session, printer_id, write=True)
    camera = _camera(session, printer_id, camera_id)
    _role(session, user, printer_id, manage=True)
    fields = payload.model_fields_set & SOURCE_FIELDS
    if fields:
        _require_superuser(user)
        if camera.kind == CameraKind.BAMBU_CHAMBER or (
            camera.kind == CameraKind.MOONRAKER_WEBCAM and "url" in fields
        ):
            raise _error("camera_provider_source_fixed", ErrorKind.INVALID)
        if "url" in fields:
            if payload.url is None:
                raise _error("camera_source_required", ErrorKind.INVALID)
            url = payload.url.get_secret_value()
            camera.url = (
                url if camera.kind == CameraKind.GATEWAY else _normalize_direct_url(url)
            )
        if "credential" in fields:
            camera.credential = _credential_value(payload.credential)
        if payload.transcode is not None:
            camera.transcode = payload.transcode
        if payload.hardware is not None:
            camera.hardware = payload.hardware
        _validate_source(_stored_source(camera))
        camera.config_version = uuid4()
    if payload.name is not None:
        camera.name = payload.name
    if payload.enabled is not None:
        if camera.enabled != payload.enabled:
            camera.config_version = uuid4()
        camera.enabled = payload.enabled
    if payload.is_primary is not None:
        _set_primary(session, camera, payload.is_primary)
    elif not camera.enabled:
        camera.is_primary = False
    camera.updated_by = user.id
    camera.updated_at = utcnow()
    result = _read(camera, printer)
    watch_printers_with_cameras(session, user.id)
    session.commit()
    return result


def remove(session: Session, user: User, printer_id: int, camera_id: UUID) -> None:
    _printer(session, printer_id, write=True)
    camera = _camera(session, printer_id, camera_id)
    _role(session, user, printer_id, manage=True)
    session.delete(camera)
    session.commit()


def capture_target(
    session: Session,
    user: User,
    printer_id: int,
    camera_id: UUID,
    *,
    test: bool = False,
) -> CaptureTarget:
    printer = _printer(session, printer_id)
    camera = _camera(session, printer_id, camera_id)
    _role(session, user, printer_id, manage=test)
    if not camera.enabled and not test:
        raise _error("camera_disabled", ErrorKind.NOT_FOUND)
    target = _capture_target(printer, camera)
    session.rollback()
    return target


def _capture_target(printer: Printer, camera: PrinterCamera) -> CaptureTarget:
    chamber = camera.kind == CameraKind.BAMBU_CHAMBER
    return CaptureTarget(
        camera.printer_id,
        camera.id,
        camera.config_version,
        printer.edit_version if chamber else 0,
        _chamber_source(printer) if chamber else _stored_source(camera),
        settings.camera_allowed_networks,
        settings.camera_gateway_url,
    )


def primary_capture_target(session: Session, printer_id: int) -> CaptureTarget | None:
    """The camera background work photographs a printer with, chosen for no user."""
    chosen = session.exec(
        select(Printer, PrinterCamera)
        .join(PrinterCamera, col(PrinterCamera.printer_id) == col(Printer.id))
        .where(
            Printer.id == printer_id,
            live(Printer),
            col(PrinterCamera.enabled).is_(True),
        )
        .order_by(
            col(PrinterCamera.is_primary).desc(),
            PrinterCamera.name,
            col(PrinterCamera.id),
        )
        .limit(1)
    ).first()
    if chosen is None:
        return None
    try:
        return _capture_target(*chosen)
    except OperationError as error:
        raise CameraUnavailable(error.code) from None


def set_photo_on_finish(
    session: Session, user: User, printer_id: int, enabled: bool
) -> None:
    """Choose whether this printer's prints end with a photo."""
    printer = _printer(session, printer_id, write=True)
    _role(session, user, printer_id, manage=True)
    printer.photo_on_finish = enabled
    session.add(printer)
    session.commit()


def photographs_finish(session: Session, printer: Printer) -> bool:
    """Whether a print that ends now on this printer should be photographed."""
    if not printer.photo_on_finish or not settings.camera_allowed_networks.strip():
        return False
    return (
        session.exec(
            select(PrinterCamera.id)
            .where(
                PrinterCamera.printer_id == printer.id,
                col(PrinterCamera.enabled).is_(True),
            )
            .limit(1)
        ).first()
        is not None
    )


def can_view(session: Session, user: User, printer_id: int) -> bool:
    return (
        user.is_superuser
        or session.get(PrinterCameraPermission, (printer_id, user.id)) is not None
    )


def require_manage(session: Session, user: User, printer_id: int) -> None:
    _printer(session, printer_id)
    _role(session, user, printer_id, manage=True)


def require_view(session: Session, user: User, printer_id: int) -> None:
    """Refuse a printer's camera images to anyone without a camera grant."""
    _printer(session, printer_id)
    _role(session, user, printer_id)


def list_permissions(
    session: Session, user: User, printer_id: int
) -> list[CameraPermissionRead]:
    _require_superuser(user)
    _printer(session, printer_id)
    rows = session.exec(
        select(PrinterCameraPermission)
        .where(PrinterCameraPermission.printer_id == printer_id)
        .order_by(col(PrinterCameraPermission.user_id))
    ).all()
    return [CameraPermissionRead(user_id=row.user_id, role=row.role) for row in rows]


def set_permission(
    session: Session, user: User, printer_id: int, user_id: int, role: CameraRole | None
) -> None:
    _require_superuser(user)
    _printer(session, printer_id, write=True)
    grant = session.get(PrinterCameraPermission, (printer_id, user_id))
    if role is None:
        if grant is not None:
            session.delete(grant)
    else:
        target = session.exec(
            select(User).where(User.id == user_id, live(User))
        ).first()
        if target is None:
            raise _error("user_not_found", ErrorKind.NOT_FOUND)
        if target.is_superuser:
            raise _error("camera_superuser_implicit", ErrorKind.INVALID)
        if grant is None:
            session.add(
                PrinterCameraPermission(
                    printer_id=printer_id, user_id=user_id, role=role
                )
            )
        else:
            grant.role = role
    session.commit()
