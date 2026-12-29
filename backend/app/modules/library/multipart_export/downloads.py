"""Who may download an export's file, and for how long."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlmodel import Session

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import CollectionRole, MultipartExport, User
from app.modules.identity import rbac

from . import catalog, naming, requests
from .requests import RecordedRequest


@dataclass(frozen=True)
class Download:
    path: Path
    filename: str


def resolve(session: Session, user: User, export_id: str, number: int) -> Download:
    """The file, for the owner alone and while every source stays theirs to read.

    Another user's export reads as missing. One whose Models were hidden from
    the owner or moved to Trash since is gone, even before it expires.
    """
    row = session.get(MultipartExport, export_id)
    if row is None or row.owner_user_id != user.id or number > row.file_count:
        raise OperationError("multipart_export_not_found", kind=ErrorKind.NOT_FOUND)
    path = requests.file_path(row.id, number)
    if ensure_utc(row.expires_at) <= utcnow() or not path.is_file():
        raise OperationError("multipart_export_expired", kind=ErrorKind.GONE)
    rbac.require_multipart_model(
        session, user, row.multipart_model_id, CollectionRole.VIEW
    )
    readable = {
        file.id
        for part in catalog.load(session, user, row.multipart_model_id).parts
        for file in part.files
    }
    asked = {part.file_id for part in RecordedRequest.loads(row.request_json).parts}
    if not asked <= readable:
        raise OperationError("multipart_export_expired", kind=ErrorKind.GONE)
    return Download(path, naming.filename(row.name, number, row.file_count))
