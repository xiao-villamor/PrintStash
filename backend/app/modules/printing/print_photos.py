"""Keep and serve the camera photos of a print attempt."""

import hashlib
import io
import warnings
from collections.abc import Collection
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import NotNullable
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql import ColumnElement
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    PrintFailureAlert,
    PrintJob,
    PrintPhoto,
    PrintPhotoKind,
    PrintPhotoType,
    PrintTimelapse,
    User,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.modules.media.thumbnail import (
    PhotoSize,
    ThumbnailValidationError,
    to_photo_webp,
)
from app.modules.printing import cameras
from app.modules.printing.camera_media.frames import Frame
from app.modules.printing.camera_media.network import CameraUnavailable
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import (
    abandon_publication,
    adopt_publication,
    prepare_bytes,
)

MAX_PHOTO_PIXELS = 25_000_000
_EXTENSIONS = {PrintPhotoType.JPEG: "jpg", PrintPhotoType.PNG: "png"}


@dataclass(frozen=True)
class PhotoContent:
    data: bytes
    media_type: str


def _dimensions(frame: Frame) -> tuple[int, int]:
    from PIL import Image

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(frame.data), formats=("JPEG", "PNG")) as image:
                width, height = image.size
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombWarning) as exc:
        raise CameraUnavailable("camera_invalid_image") from exc
    if not 0 < width * height <= MAX_PHOTO_PIXELS:
        raise CameraUnavailable("camera_invalid_image")
    return width, height


def _finish_photo(session: Session, job_id: int) -> PrintPhoto | None:
    return session.exec(
        select(PrintPhoto).where(
            PrintPhoto.job_id == job_id, PrintPhoto.kind == PrintPhotoKind.FINISH
        )
    ).first()


def store_print_photo(job_id: int, kind: PrintPhotoKind, frame: Frame) -> PrintPhoto:
    """Keep a frame with its attempt. An attempt has one finish photo, the first.

    Raises ``CameraUnavailable`` when the camera sent something that is not a
    readable image, and ``OperationError`` when the attempt is gone.
    """
    width, height = _dimensions(frame)
    content_type = PrintPhotoType(frame.media_type)
    digest = hashlib.sha256(frame.data).hexdigest()
    with get_session_factory().scoped_session() as session:
        if session.get(PrintJob, job_id) is None:
            raise OperationError("print_job_not_found", kind=ErrorKind.NOT_FOUND)
        if kind is PrintPhotoKind.FINISH:
            kept = _finish_photo(session, job_id)
            if kept is not None:
                return kept
        session.rollback()
        photo = PrintPhoto(
            job_id=job_id,
            kind=kind,
            captured_at=frame.captured_at,
            filename=f"{uuid4().hex}.{_EXTENSIONS[content_type]}",
            content_type=content_type,
            size_bytes=len(frame.data),
            sha256=digest,
            width=width,
            height=height,
        )
        backend = get_backend()
        candidate = prepare_bytes(
            session,
            backend,
            backend.print_photo_key(job_id, photo.filename),
            frame.data,
            object_kind="print_photo",
            sha256=digest,
        )
        try:
            session.add(photo)
            session.flush()
            adopt_publication(session, candidate)
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            abandon_publication(session, candidate)
            kept = (
                _finish_photo(session, job_id)
                if kind is PrintPhotoKind.FINISH
                else None
            )
            if kept is not None:
                return kept
            raise OperationError(
                "print_job_not_found", kind=ErrorKind.NOT_FOUND
            ) from exc
        except Exception:
            session.rollback()
            abandon_publication(session, candidate)
            raise
        session.refresh(photo)
        return photo


def _visible_job(session: Session, user: User, printer_id: int, job_id: int) -> None:
    cameras.require_view(session, user, printer_id)
    found = session.exec(
        select(PrintJob.id).where(
            PrintJob.id == job_id, PrintJob.printer_id == printer_id, live(PrintJob)
        )
    ).first()
    if found is None:
        raise OperationError("print_job_not_found", kind=ErrorKind.NOT_FOUND)


def list_photos(
    session: Session, user: User, printer_id: int, job_id: int, *, limit: int
) -> list[PrintPhoto]:
    _visible_job(session, user, printer_id, job_id)
    return list(
        session.exec(
            select(PrintPhoto)
            .where(PrintPhoto.job_id == job_id)
            .order_by(col(PrintPhoto.captured_at), col(PrintPhoto.id))
            .limit(limit)
        )
    )


def photo_alerts(
    session: Session, photo_ids: Collection[int]
) -> dict[int, PrintFailureAlert]:
    """The failure alert behind each photo. The caller already checked camera access."""
    if not photo_ids:
        return {}
    alerts = session.exec(
        select(PrintFailureAlert).where(col(PrintFailureAlert.photo_id).in_(photo_ids))
    )
    return {alert.photo_id: alert for alert in alerts if alert.photo_id is not None}


def get_photo(
    session: Session, user: User, printer_id: int, job_id: int, photo_id: int
) -> PrintPhoto:
    _visible_job(session, user, printer_id, job_id)
    photo = session.get(PrintPhoto, photo_id)
    if photo is None or photo.job_id != job_id:
        raise OperationError("print_photo_not_found", kind=ErrorKind.NOT_FOUND)
    return photo


def finish_photo_ids(session: Session, job_ids: Collection[int]) -> dict[int, int]:
    """The finish photo of each attempt that has one.

    Callers must check camera access or the waiting print's bed label policy
    before revealing a photo.
    """
    if not job_ids:
        return {}
    return dict(
        session.exec(
            select(PrintPhoto.job_id, NotNullable(col(PrintPhoto.id))).where(
                col(PrintPhoto.job_id).in_(job_ids),
                PrintPhoto.kind == PrintPhotoKind.FINISH,
            )
        ).all()
    )


def owned_keys(
    session: Session, jobs: ColumnElement[bool]
) -> list[tuple[str, bool, str, int]]:
    """The stored objects that leave with these attempts, as a purge names them."""
    backend = get_backend()
    videos = session.exec(
        select(PrintTimelapse)
        .join(PrintJob, col(PrintJob.id) == col(PrintTimelapse.job_id))
        .where(jobs, col(PrintTimelapse.sha256).is_not(None))
    ).all()
    photos = session.exec(
        select(PrintPhoto)
        .join(PrintJob, col(PrintJob.id) == col(PrintPhoto.job_id))
        .where(jobs)
    )
    return [
        (
            backend.print_photo_key(photo.job_id, photo.filename),
            True,
            "print_photo",
            photo.id,
        )
        for photo in photos
        if photo.id is not None
    ] + [
        (
            backend.print_photo_key(video.job_id, video.token),
            True,
            "print_timelapse",
            video.job_id,
        )
        for video in videos
    ]


def read_original(job_id: int, filename: str) -> bytes:
    backend = get_backend()
    return backend.read_bytes(backend.print_photo_key(job_id, filename))


def read_photo(photo: PrintPhoto) -> PhotoContent:
    try:
        data = read_original(photo.job_id, photo.filename)
    except FileNotFoundError as exc:
        raise OperationError("print_photo_blob_missing", kind=ErrorKind.GONE) from exc
    return PhotoContent(data, photo.content_type.value)


def read_thumbnail(photo: PrintPhoto) -> PhotoContent:
    try:
        reduced = to_photo_webp(read_photo(photo).data, size=PhotoSize.THUMBNAIL)
    except ThumbnailValidationError as exc:
        raise OperationError("print_photo_unreadable", kind=ErrorKind.GONE) from exc
    return PhotoContent(reduced.data, "image/webp")
