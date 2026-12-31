from __future__ import annotations

import json
import sqlite3

from sqlalchemy import ColumnElement
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import Collection, SavedView, User
from app.db.stored_ids import stored_id
from app.modules.identity import rbac
from app.schemas.saved_views import (
    SavedViewCreate,
    SavedViewDestination,
    SavedViewFilters,
    SavedViewRead,
    SavedViewUpdate,
)

RELINK_KEY = "relink"
"""Marks a stored view whose collection path came from another library."""


class SavedViewConflict(Exception):
    pass


def uses_retired_filter(raw_filters: str) -> bool:
    """Keep unsupported legacy views stored without broadening their results."""
    filters = json.loads(raw_filters)
    return any(key in filters for key in ("family_id", "family_role", "in_family")) or (
        filters.get("browse") == "families_collapsed"
    )


def _readable_collection(
    session: Session, user_id: int, condition: ColumnElement[bool]
) -> Collection | None:
    user = session.get(User, user_id)
    if user is None:
        return None
    return session.exec(
        select(Collection).where(
            condition,
            col(Collection.id).in_(rbac.accessible_collection_ids_stmt(session, user)),
        )
    ).first()


def _destination(
    session: Session, row: SavedView, filters: SavedViewFilters, *, relink: bool
) -> SavedViewDestination:
    """Point *filters* at the collection the view was saved for.

    A path alone proves nothing: renaming any folder above it gives the same path
    to another collection without a trace in that collection's own edits.
    """
    if relink:
        return SavedViewDestination.UNCONFIRMED
    if filters.collection_id is not None:
        found = _readable_collection(
            session, row.user_id, col(Collection.id) == filters.collection_id
        )
        filters.collection_id = None if found is None else stored_id(found)
        filters.collection = None if found is None else found.path
        if found is None:
            return SavedViewDestination.UNAVAILABLE
        return SavedViewDestination.COLLECTION
    if filters.collection is None:
        return SavedViewDestination.LIBRARY
    return SavedViewDestination.UNCONFIRMED


def _stored_filters(session: Session, user_id: int, filters: SavedViewFilters) -> str:
    """Encode *filters* with the identity of their collection, while it is known."""
    if filters.collection_id is not None:
        found = _readable_collection(
            session, user_id, col(Collection.id) == filters.collection_id
        )
        if found is None:
            raise OperationError("collection_not_found", kind=ErrorKind.NOT_FOUND)
    elif filters.collection is not None:
        found = _readable_collection(
            session, user_id, col(Collection.path) == filters.collection
        )
    else:
        found = None
    if found is not None:
        filters = filters.model_copy(
            update={"collection_id": stored_id(found), "collection": found.path}
        )
    return filters.model_dump_json(exclude_none=True)


def _read(session: Session, row: SavedView) -> SavedViewRead:
    raw = json.loads(row.filters_json)
    relink = raw.pop(RELINK_KEY, False)
    # Compatibility is only for stored legacy presentation values. New writes
    # are validated by SavedViewFilters and reject retired mode names.
    if "library_view" not in raw or raw["library_view"] in {"organized", "components"}:
        raw["library_view"] = "all"
    filters = SavedViewFilters.model_validate(raw)
    destination = _destination(session, row, filters, relink=relink)
    return SavedViewRead(
        id=stored_id(row),
        name=row.name,
        filters=filters,
        destination=destination,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def list_for_user(session: Session, user_id: int) -> list[SavedViewRead]:
    rows = session.exec(
        select(SavedView)
        .where(SavedView.user_id == user_id)
        .order_by(col(SavedView.name).asc(), col(SavedView.id).asc())
    ).all()
    return [
        _read(session, row) for row in rows if not uses_retired_filter(row.filters_json)
    ]


def get_for_user(session: Session, user_id: int, view_id: int) -> SavedViewRead | None:
    row = session.exec(
        select(SavedView).where(SavedView.id == view_id, SavedView.user_id == user_id)
    ).first()
    return (
        _read(session, row)
        if row and not uses_retired_filter(row.filters_json)
        else None
    )


def _duplicate_name(error: IntegrityError) -> bool:
    cause = error.orig
    if isinstance(cause, sqlite3.IntegrityError):
        return (
            cause.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_UNIQUE
            and str(cause)
            == "UNIQUE constraint failed: saved_views.user_id, saved_views.name"
        )
    diagnostic = getattr(cause, "diag", None)
    return getattr(diagnostic, "constraint_name", None) == "uq_saved_views_user_name"


def _save(session: Session, row: SavedView) -> SavedViewRead:
    session.add(row)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if not _duplicate_name(exc):
            raise
        raise SavedViewConflict from exc
    session.refresh(row)
    return _read(session, row)


def create(session: Session, user_id: int, payload: SavedViewCreate) -> SavedViewRead:
    row = SavedView(
        user_id=user_id,
        name=payload.name,
        filters_json=_stored_filters(session, user_id, payload.filters),
    )
    return _save(session, row)


def _still_unproven(stored: dict, filters: SavedViewFilters) -> bool:
    """Whether *filters* only repeat a path whose collection nobody has confirmed."""
    return (
        filters.collection_id is None
        and filters.collection is not None
        and stored.get("collection_id") is None
        and stored.get("collection") == filters.collection
    )


def update(
    session: Session, user_id: int, view_id: int, payload: SavedViewUpdate
) -> SavedViewRead | None:
    row = session.exec(
        select(SavedView).where(SavedView.id == view_id, SavedView.user_id == user_id)
    ).first()
    if row is None or uses_retired_filter(row.filters_json):
        return None
    if payload.name is not None:
        row.name = payload.name
    if payload.filters is not None:
        stored = json.loads(row.filters_json)
        if _still_unproven(stored, payload.filters):
            kept = payload.filters.model_dump(mode="json", exclude_none=True)
            row.filters_json = json.dumps(
                kept | {k: v for k, v in stored.items() if k == RELINK_KEY}
            )
        else:
            row.filters_json = _stored_filters(session, user_id, payload.filters)
    row.updated_at = utcnow()
    return _save(session, row)


def delete(session: Session, user_id: int, view_id: int) -> bool:
    row = session.exec(
        select(SavedView).where(SavedView.id == view_id, SavedView.user_id == user_id)
    ).first()
    if row is None:
        return False
    session.delete(row)
    session.commit()
    return True
