"""The Saved Views of the person who exports or imports a library.

Owns which views travel in an archive and how they are added on the other side: by
name, and never over a view that already exists.
"""

from __future__ import annotations

import json

from sqlmodel import Session, select

from app.db.models import Collection, SavedView, User
from app.db.stored_ids import stored_id
from app.modules.library import saved_views
from app.schemas.saved_views import SavedViewDestination


def _retired_group_filter(row: dict) -> bool:
    filters = row.get("filters", {})
    return (
        "family_export_id" in row
        or any(key in filters for key in ("family_id", "family_role", "in_family"))
        or filters.get("browse") == "families_collapsed"
    )


def _identity(collection: Collection) -> dict:
    """What only this collection of this library can answer to."""
    return {
        "id": stored_id(collection),
        "epoch": collection.edit_epoch,
        "created_at": collection.created_at.isoformat(),
    }


def export_saved_views(session: Session, user: User) -> list[dict]:
    """The views as they travel: by path, beside the identity of what it names."""
    result = []
    for view in saved_views.list_for_user(session, stored_id(user)):
        if view.destination is SavedViewDestination.UNAVAILABLE:
            continue
        item = {
            "name": view.name,
            "filters": view.filters.model_dump(
                mode="json", exclude_defaults=True, exclude={"collection_id"}
            ),
        }
        if view.filters.collection_id is not None:
            collection = session.get_one(Collection, view.filters.collection_id)
            item["collection_identity"] = _identity(collection)
        result.append(item)
    return result


def _imported_filters(session: Session, row: dict) -> dict:
    """Name a collection only by its proven identity, never by a path in use here."""
    filters = dict(row.get("filters", {}))
    filters.pop("collection_id", None)
    filters.pop(saved_views.RELINK_KEY, None)
    if filters.get("collection") is None:
        return filters
    identity = row.get("collection_identity")
    found = session.get(Collection, identity["id"]) if identity else None
    if found is not None and _identity(found) == identity:
        filters["collection_id"] = stored_id(found)
    else:
        filters[saved_views.RELINK_KEY] = True
    return filters


def import_saved_views(session: Session, user: User, rows: list[dict]) -> None:
    for row in rows:
        if _retired_group_filter(row):
            continue
        if (
            session.exec(
                select(SavedView.id).where(
                    SavedView.user_id == user.id, SavedView.name == row["name"]
                )
            ).first()
            is not None
        ):
            continue
        session.add(
            SavedView(
                user_id=stored_id(user),
                name=row["name"],
                filters_json=json.dumps(_imported_filters(session, row)),
            )
        )
    session.commit()
