"""Create a Markdown document once for each request that asks for it.

A caller that never saw the answer repeats its request under the same key and
gets the document that request already made. Requests without a key are never
recognized as repeats.
"""

from __future__ import annotations

from hashlib import sha256
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import CollectionRole, Document, DocumentKind, User
from app.db.projections import content_changed
from app.db.stored_ids import stored_id
from app.modules.identity import rbac
from app.modules.library import document_access
from app.schemas.documents import DocumentCreate


def _request_identity(
    payload: DocumentCreate, user: User, request_id: UUID
) -> tuple[str, str]:
    key = sha256(f"{user.id}:{request_id}".encode()).hexdigest()
    exclude = {"model_visibility"} if payload.model_visibility is None else set()
    return key, sha256(payload.model_dump_json(exclude=exclude).encode()).hexdigest()


def _created_by(
    session: Session, user: User, key: str, fingerprint: str
) -> Document | None:
    """The document this exact request already created, if its reply was lost."""
    document = session.exec(
        select(Document).where(col(Document.create_request_key) == key)
    ).one_or_none()
    if document is None:
        return None
    if (
        document.create_request_fingerprint != fingerprint
        or document.deleted_at is not None
    ):
        raise OperationError("document_request_conflict", kind=ErrorKind.CONFLICT)
    rbac.require_collection_role(
        session,
        user,
        document_access.collection_id(session, document),
        CollectionRole.EDIT,
    )
    return document


def create_markdown(
    session: Session,
    user: User,
    payload: DocumentCreate,
    *,
    collection_id: int | None,
    request_id: UUID | None,
) -> Document:
    """Commit the document in a scope that the caller has already authorized."""
    identity = None
    if request_id is not None:
        identity = _request_identity(payload, user, request_id)
        created = _created_by(session, user, *identity)
        if created is not None:
            return created
    key, fingerprint = identity or (None, None)
    document = Document(
        name=payload.name.strip(),
        kind=DocumentKind.MARKDOWN,
        collection_id=collection_id,
        multipart_model_id=payload.multipart_model_id,
        model_id=payload.model_id,
        body=payload.body or "",
        create_request_key=key,
        create_request_fingerprint=fingerprint,
        created_by=user.id,
        updated_by=user.id,
    )
    document_access.set_visibility(document, payload.model_visibility)
    session.add(document)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        if identity is None:
            raise
        created = _created_by(session, user, *identity)
        if created is None:
            raise
        return created
    content_changed(session, "document", [stored_id(document)])
    session.commit()
    session.refresh(document)
    return document
