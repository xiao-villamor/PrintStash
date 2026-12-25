"""Removing a Library source from the catalog."""

from __future__ import annotations

from itertools import batched
from typing import cast

from sqlalchemy import update
from sqlalchemy.orm import QueryableAttribute, lazyload
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import Collection, File, Model, Tag
from app.db.projections import content_changed
from app.db.scopes import live


def purge_library_index(session: Session, library_id: int) -> int:
    """Soft-delete every indexed file for a library and trash now-empty models.

    Used when a library is removed. NAS bytes are never touched. Returns the
    number of files trashed.

    Every file is detached from the library, the ones already in the trash too:
    ``files.external_library_id`` is a RESTRICT foreign key on a fresh install
    and absent on an upgraded one, so a file left pointing at the library makes
    its deletion fail or not depending on how the database came to exist.
    """
    now = utcnow()
    files = session.exec(
        select(File).where(File.external_library_id == library_id, live(File))
    ).all()
    affected_models: set[int] = set()
    for f in files:
        f.deleted_at = now
        f.external_library_id = None
        session.add(f)
        if f.model_id is not None:
            affected_models.add(f.model_id)
    session.exec(
        update(File)
        .where(col(File.external_library_id) == library_id)
        .values(external_library_id=None)
    )
    content_changed(session, "model", affected_models)
    session.commit()

    surviving_file = (
        select(col(File.id)).where(File.model_id == Model.id, live(File)).exists()
    )
    for model_ids in batched(sorted(affected_models), 500, strict=False):
        empty_models = session.exec(
            select(Model)
            .options(
                lazyload(cast("QueryableAttribute[list[Tag]]", Model.tags)),
                lazyload(
                    cast("QueryableAttribute[Collection | None]", Model.collection_rel)
                ),
            )
            .where(col(Model.id).in_(model_ids), live(Model), ~surviving_file)
        ).all()
        for model in empty_models:
            model.deleted_at = now
            model.updated_at = now
            session.add(model)
    content_changed(session, "model", affected_models)
    session.commit()
    return len(files)
