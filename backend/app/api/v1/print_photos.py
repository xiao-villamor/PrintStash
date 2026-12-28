"""Print photos, seen by the people who may see the printer's camera."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlmodel import Session

from app.core.security import require_user
from app.db.models import User
from app.db.session import get_session
from app.modules.media.thumbnail import PhotoSize
from app.modules.printing import print_photos
from app.modules.storage.artifact_delivery import etag_matches
from app.schemas.print_photos import PrintPhotoRead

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
    return [
        PrintPhotoRead.model_validate(photo)
        for photo in print_photos.list_photos(
            session, user, printer_id, job_id, limit=limit
        )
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
