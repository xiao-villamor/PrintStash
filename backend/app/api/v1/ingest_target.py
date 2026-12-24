"""Destination checks shared by direct ingestion and resumable uploads."""

from fastapi import HTTPException
from sqlmodel import Session

from app.db.models import CollectionRole, ExternalLibrary, User
from app.modules.administration.runtime_config import external_libraries_enabled
from app.modules.identity import rbac
from app.modules.library import taxonomy


def require_ingest_target(
    session: Session,
    user: User,
    collection: str | None,
    *,
    target_library_id: int | None = None,
    expected_collection_id: int | None = None,
) -> None:
    if expected_collection_id is not None and target_library_id is not None:
        raise HTTPException(status_code=403, detail="mcp_upload_target_denied")
    _require_ingest_collection(session, user, collection, expected_collection_id)
    _validate_target_library(session, target_library_id)


def _require_ingest_collection(
    session: Session,
    user: User,
    collection: str | None,
    expected_collection_id: int | None,
) -> None:
    if not collection or not collection.strip():
        if expected_collection_id is not None or not user.is_superuser:
            raise HTTPException(status_code=403, detail="collection_required")
        return
    row = taxonomy.find_collection(session, collection)
    if expected_collection_id is not None and (
        row is None or row.id != expected_collection_id
    ):
        raise HTTPException(status_code=403, detail="collection_permission_denied")
    if row is None:
        if not user.is_superuser:
            raise HTTPException(
                status_code=403,
                detail="collection_permission_denied",
            )
        return
    rbac.require_collection_role(session, user, row.id, CollectionRole.EDIT)


def _validate_target_library(session: Session, library_id: int | None) -> None:
    """Reject a write-back target unless mirroring is on and the library exists."""
    if library_id is None:
        return
    if not external_libraries_enabled(session):
        raise HTTPException(status_code=400, detail="external_libraries_disabled")
    library = session.get(ExternalLibrary, library_id)
    if library is None or not library.enabled:
        raise HTTPException(status_code=400, detail="library_not_found")
