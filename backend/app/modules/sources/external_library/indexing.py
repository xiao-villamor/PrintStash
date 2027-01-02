"""What both scans do with a file's bytes once they hold them."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import Collection, File, Model
from app.modules.ingestion.ingestion import resolve_or_create_model
from app.modules.storage.hashing import sha256_file

from ..linked_files import invalidate_derivatives


def model_for(
    session: Session,
    *,
    blob_hash: str,
    name: str,
    home: Callable[[], Collection | None],
) -> tuple[Model, bool]:
    """The Model these bytes belong to, and whether this attempt created it.

    Bytes the catalog already knows join their Model, which keeps the
    Collection it has.
    """
    model, created = resolve_or_create_model(
        session,
        dedup_hash=blob_hash,
        model_name=name,
        actor=None,
        collection=home,
    )
    if not created and model.collection_id is None:
        collection = home()
        if collection is not None:
            model.collection_id = collection.id
            session.add(model)
            session.commit()
            session.refresh(model)
    return model, created


def reindex_changed(
    session: Session,
    file_row: File,
    read_path: Path,
    size: int,
    mtime: float | None,
    *,
    prepare: Callable[[str], bool] | None = None,
) -> bool:
    """Refresh an indexed file whose source markers changed, or are overdue.

    Returns True if the content actually changed (its derivatives are then
    re-derived), False when only the markers moved (we just record the new
    signature). A changed signature and the invalidation of what was derived
    from the old bytes are one commit, so neither is ever confirmed alone.
    """
    new_hash = sha256_file(read_path)
    changed = new_hash != file_row.sha256
    if prepare is not None and not prepare(new_hash):
        session.rollback()
        return False
    file_row.size_bytes = size
    file_row.source_mtime = mtime
    file_row.source_verified_at = utcnow()
    if changed:
        file_row.sha256 = new_hash
        file_row.uploaded_at = utcnow()
    session.add(file_row)
    if changed:
        invalidate_derivatives(session, file_row)
    else:
        session.commit()
    return changed
