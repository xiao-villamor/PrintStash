"""Catalog changes to linked files, the Artifacts a Library source indexes.

A scan, and the indexing of the models inside a source's archives, change
linked files the same ways: their bytes changed (derivatives are stale), they
moved inside the source (the File follows), or they are gone (the File is
trashed, and its Model with it once nothing else of it is live). Source bytes
are never touched.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Callable

from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    Collection,
    ExternalLibrary,
    ExternalLibraryCollectionMode,
    File,
    Model,
)
from app.db.projections import content_changed
from app.db.scopes import live
from app.modules.library.source_tombstones import reserve_moved_revision


def invalidate_derivatives(session: Session, file_row: File) -> None:
    """Bytes behind an indexed Artifact changed: its derivatives are stale.

    A derivative is a function of an Artifact's bytes, and an external
    Artifact's row survives an in-place edit on the NAS. Forgetting every kind
    at its current recipe makes the derivative sources re-derive it; the old
    outputs stay visible until the new ones are ready.
    """
    from app.modules.derivatives import records
    from app.modules.derivatives.jobs import nudge_for
    from app.modules.derivatives.kinds import recipes_for

    records.invalidate(session, file_row, list(recipes_for(file_row)))
    session.commit()
    session.refresh(file_row)
    nudge_for(session, file_row)


def move_linked_file(
    session: Session,
    file_row: File,
    *,
    path: str,
    source_key: str,
    source_mtime: float | None,
) -> None:
    """Point an indexed Artifact at the new location of its unchanged bytes.

    A file moved or renamed inside its source keeps its File: its id, its
    derivatives (a function of the bytes, which are the same) and every link
    to it. Only the location changes.
    """
    reserve_moved_revision(session, file_row, source_key)
    file_row.path = path
    file_row.source_key = source_key
    file_row.original_filename = PurePosixPath(source_key).name
    file_row.source_mtime = source_mtime
    file_row.source_verified_at = utcnow()
    session.add(file_row)
    content_changed(session, "model", [file_row.model_id])
    session.commit()


def follow_moved_models(
    session: Session,
    library: ExternalLibrary,
    model_ids: set[int],
    collection_for: Callable[[str], Collection | None],
) -> None:
    """File a moved Model under the mirrored folder that now holds it.

    Only when every live file of the Model in this source shares one folder:
    a Model split across folders keeps the collection it has, and so does one
    whose folder maps to no collection. ``collection_for`` maps one of the
    files' source keys to its mirrored collection.
    """
    if library.collection_mode != ExternalLibraryCollectionMode.MIRROR:
        return
    for model_id in sorted(model_ids):
        keys = session.exec(
            select(File.source_key).where(
                File.model_id == model_id,
                File.external_library_id == library.id,
                live(File),
            )
        ).all()
        present = [key for key in keys if key]
        if len({PurePosixPath(key).parent for key in present}) != 1:
            continue
        model = session.get(Model, model_id)
        collection = collection_for(present[0])
        if model is None or collection is None or model.collection_id == collection.id:
            continue
        model.collection_id = collection.id
        session.add(model)
        content_changed(session, "model", [model_id])
        session.commit()


def remove_linked_file(session: Session, file_row: File) -> None:
    """Soft-delete a file whose on-disk source is gone; trash the model if it
    becomes empty. NAS bytes are never touched (the file is already gone)."""
    now = utcnow()
    file_row.deleted_at = now
    session.add(file_row)
    content_changed(session, "model", [file_row.model_id])
    session.commit()

    remaining = session.exec(
        select(File).where(File.model_id == file_row.model_id, live(File))
    ).first()
    if remaining is None:
        model = session.get(Model, file_row.model_id)
        if model is not None and model.deleted_at is None:
            model.deleted_at = now
            model.updated_at = now
            session.add(model)
            content_changed(session, "model", [model.id])
            session.commit()
