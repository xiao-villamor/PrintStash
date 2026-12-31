"""Print photos, seen by the people who may see the printer's camera."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlmodel import Session

from app.core.security import require_user
from app.db.models import User
from app.db.session import get_session
from app.db.stored_ids import stored_id
from app.modules.media.thumbnail import PhotoSize
from app.modules.printing import print_photos
from app.modules.storage.artifact_delivery import etag_matches
from app.schemas.print_photos import PhotoAlertRead, PrintPhotoRead

router = APIRouter(
    prefix="/printers/{printer_id}/jobs/{job_id}/photos", tags=["print photos"]
)
UserDep = Annotated[User, Depends(require_user)]
SessionDep = Annotated[Session, Depends(get_session)]


@router.get("", summary="List the camera photos of a print")
def list_print_photos(
    printer_id: int,
    job_id: int,
    user: UserDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[PrintPhotoRead]:
    photos = print_photos.list_photos(session, user, printer_id, job_id, limit=limit)
    alerts = print_photos.photo_alerts(session, {stored_id(photo) for photo in photos})
    return [
        PrintPhotoRead(
            id=stored_id(photo),
            kind=photo.kind,
            captured_at=photo.captured_at,
            content_type=photo.content_type,
            size_bytes=photo.size_bytes,
            width=photo.width,
            height=photo.height,
            alert=(
                PhotoAlertRead.model_validate(alert)
                if (alert := alerts.get(stored_id(photo))) is not None
                else None
            ),
        )
        for photo in photos
    ]


@router.get(
    "/{photo_id}",
    response_class=Response,
    summary="Read one camera photo of a print",
)
def read_print_photo(
    printer_id: int,
    job_id: int,
    photo_id: int,
    request: Request,
    user: UserDep,
    session: SessionDep,
    size: PhotoSize = PhotoSize.ORIGINAL,
) -> Response:
    photo = print_photos.get_photo(session, user, printer_id, job_id, photo_id)
    headers = {
        "Cache-Control": "private, no-cache",
        "ETag": f'"print-photo-{photo.id}-{photo.sha256}-{size.value}"',
        "X-Content-Type-Options": "nosniff",
    }
    known = request.headers.get("if-none-match")
    if known is not None and etag_matches(known, headers["ETag"]):
        return Response(status_code=304, headers=headers)
    content = (
        print_photos.read_thumbnail(photo)
        if size is PhotoSize.THUMBNAIL
        else print_photos.read_photo(photo)
    )
    return Response(content.data, media_type=content.media_type, headers=headers)
