"""Where a row that leaves the Trash goes back to."""

from sqlmodel import Session

from app.db.models import Collection, Document, Model, MultipartModel


def restore_destination(
    session: Session, row: Model | MultipartModel | Document
) -> int | None:
    """The collection a trashed row returns to, or None for the library root.

    A collection deleted after the row went to the Trash no longer shows what it
    holds, so its rows return to the root, as recursive trash leaves them.
    """
    if row.collection_id is None:
        return None
    collection = session.get(Collection, row.collection_id)
    if collection is None or collection.deleted_at is not None:
        return None
    return row.collection_id
