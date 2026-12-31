"""The Collection and tags an upload asks for, attached to its Model."""

from __future__ import annotations

from collections.abc import Callable
from typing import Optional

from sqlmodel import Session, select

from app.db.models import Collection, Model, ModelTagLink
from app.db.projections import content_changed
from app.modules.library import taxonomy


def resolved_once(session: Session, path: str) -> Callable[[], Collection | None]:
    """Resolve ``path`` on first use only: creating a Model and attaching its
    taxonomy both ask for the same Collection in one commit."""
    resolved: list[Collection | None] = []

    def resolve() -> Collection | None:
        if not resolved:
            resolved.append(taxonomy.resolve_or_create_collection(session, path))
        return resolved[0]

    return resolve


def apply_taxonomy(
    session: Session,
    model: Model,
    collection: Callable[[], Collection | None] | None,
    tags_raw: Optional[str],
    *,
    overwrite_collection: bool = False,
) -> None:
    """Resolve & attach collection + tags. Idempotent.

    ``collection`` resolves the requested Collection; a Model that is already
    there is neither rewritten nor re-announced.
    """
    if collection is not None:
        cat = collection()
        if cat is not None and model.collection_id != cat.id:
            if overwrite_collection or model.collection_id is None:
                model.collection_id = cat.id
                session.add(model)
                content_changed(session, "model", [model.id])
                session.commit()

    tag_names = taxonomy.parse_tag_input(tags_raw)
    if tag_names:
        new_tags = taxonomy.resolve_or_create_tags(session, tag_names)
        existing_ids = {
            row.tag_id
            for row in session.exec(
                select(ModelTagLink).where(ModelTagLink.model_id == model.id)
            ).all()
        }
        for tag in new_tags:
            if tag.id not in existing_ids:
                session.add(ModelTagLink(model_id=model.id, tag_id=tag.id))
        session.add(model)
        content_changed(session, "model", [model.id])
        session.commit()
