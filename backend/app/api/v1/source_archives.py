"""Archive files Library sources hold, listed by folder and downloadable.

A source lists its archives when its ``archive_mode`` is ``list`` or ``index``. A
folder's archives follow its collection's access; those at the library root
are visible to administrators only. A download streams the source's current
bytes and is refused when they no longer match what the last scan recorded.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlmodel import Session
from starlette.background import BackgroundTask

from app.core.security import require_user
from app.db.models import User
from app.db.session import get_session
from app.modules.sources import source_archives
from app.modules.storage.delivery_contracts import content_disposition
from app.schemas.source_archives import SourceArchivePage, SourceArchiveRead

router = APIRouter(prefix="/source-archives", tags=["source-archives"])

_MEDIA_TYPES = {
    "zip": "application/zip",
    "7z": "application/x-7z-compressed",
    "rar": "application/vnd.rar",
    "tar": "application/x-tar",
}


def _read(listed: source_archives.ListedArchive) -> SourceArchiveRead:
    archive = listed.archive
    return SourceArchiveRead(
        id=int(archive.id),  # type: ignore[arg-type]
        name=archive.name,
        format=listed.format,
        size_bytes=archive.size_bytes,
        modified_at=listed.modified_at,
        collection_id=archive.collection_id,
        library_id=archive.library_id,
        library_name=listed.library_name,
    )


@router.get(
    "",
    response_model=SourceArchivePage,
    summary="List one folder's archive files",
    description=(
        "Archives Library sources hold in one folder, by name. Omit "
        "``collection_id`` for the library root, which lists archives to "
        "administrators only."
    ),
)
def list_source_archives(
    collection_id: int | None = Query(
        default=None, description="The folder's collection; omit for the root."
    ),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> SourceArchivePage:
    items, total = source_archives.folder_archives(
        session, current_user, collection_id, limit=limit, offset=offset
    )
    return SourceArchivePage(items=[_read(item) for item in items], total=total)


@router.get(
    "/{archive_id}/download",
    summary="Download an archive file from its Library source",
    description=(
        "Streams the archive's bytes from the source. 410 when it is gone "
        "from the source, 409 when it changed since the last scan."
    ),
    response_class=StreamingResponse,
)
def download_source_archive(
    archive_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> StreamingResponse:
    listed = source_archives.visible_archive(session, current_user, archive_id)
    archive = listed.archive
    opened = source_archives.open_archive(session, archive)
    reader = opened.__enter__()

    def body():
        try:
            yield from source_archives.read_exactly(reader, archive.size_bytes)
        finally:
            opened.__exit__(None, None, None)

    return StreamingResponse(
        body(),
        media_type=_MEDIA_TYPES[listed.format.value],
        headers={
            "Content-Disposition": content_disposition(archive.name),
            "Content-Length": str(archive.size_bytes),
        },
        # Closes the source even when the body is never iterated.
        background=BackgroundTask(opened.__exit__, None, None, None),
    )
