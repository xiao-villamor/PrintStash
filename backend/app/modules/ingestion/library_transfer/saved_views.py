"""The Saved Views of the person who exports or imports a library.

Owns which views travel in an archive and how they are added on the other side: by
name, and never over a view that already exists.
"""

from __future__ import annotations

import json

from sqlmodel import Session, select

from app.db.models import SavedView, User
from app.db.stored_ids import stored_id


def _retired_group_filter(row: dict) -> bool:
    filters = row.get("filters", {})
    return (
        "family_export_id" in row
        or any(key in filters for key in ("family_id", "family_role", "in_family"))
        or filters.get("browse") == "families_collapsed"
    )


def export_saved_views(rows: list[SavedView]) -> list[dict]:
    result = []
    for row in rows:
        filters = json.loads(row.filters_json)
        item = {"name": row.name, "filters": filters}
        if not _retired_group_filter(item):
            result.append(item)
    return result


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
                filters_json=json.dumps(row.get("filters", {})),
            )
        )
    session.commit()
