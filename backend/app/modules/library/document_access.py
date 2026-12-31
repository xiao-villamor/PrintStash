"""Resolve the current Collection authority for a Document."""

from sqlalchemy import NotNullable
from sqlmodel import Session, col, or_, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import Collection, Document, DocumentVisibility, Model, User
from app.db.scopes import live
from app.modules.identity import rbac
from app.schemas.documents import SharedDocument


def collection_id(session: Session, document: Document) -> int | None:
    if document.model_id is None:
        return document.collection_id
    owner = session.exec(
        select(col(Model.collection_id), col(Model.id)).where(
            Model.id == document.model_id, live(Model)
        )
    ).one_or_none()
    if owner is None:
        raise OperationError("model_not_found", kind=ErrorKind.NOT_FOUND)
    return owner[0]


def set_visibility(document: Document, visibility: DocumentVisibility | None) -> None:
    if visibility is None:
        return
    if document.collection_id is None or document.multipart_model_id is not None:
        raise OperationError("document_scope_conflict")
    document.model_visibility = visibility


def shared_documents(
    session: Session, user: User, model: Model, *, offset: int, limit: int
) -> list[SharedDocument]:
    """Link readable guides to an authorized Model, nearest Collection first."""
    if model.collection_id is None:
        return []
    path = session.exec(
        select(Collection.path).where(
            Collection.id == model.collection_id, live(Collection)
        )
    ).one_or_none()
    if path is None:
        return []
    paths = [path[:i] for i, char in enumerate(path) if char == "/"] + [path]
    rows = session.exec(
        select(
            NotNullable(col(Document.id)),
            Document.name,
            NotNullable(col(Collection.id)),
            Collection.name,
        )
        .join(Collection, col(Collection.id) == Document.collection_id)
        .where(
            live(Document),
            col(Document.model_id).is_(None),
            col(Document.multipart_model_id).is_(None),
            col(Collection.path).in_(paths),
            col(Collection.id).in_(rbac.accessible_collection_ids_stmt(session, user)),
            or_(
                Document.model_visibility == DocumentVisibility.SUBTREE,
                (col(Collection.id) == model.collection_id)
                & (col(Document.model_visibility) == DocumentVisibility.DIRECT),
            ),
        )
        .order_by(
            col(Collection.path).desc(),
            col(Document.updated_at).desc(),
            col(Document.id).desc(),
        )
        .offset(offset)
        .limit(limit)
    )
    return [
        SharedDocument(id=doc_id, name=name, collection_id=cid, collection_name=source)
        for doc_id, name, cid, source in rows
    ]
