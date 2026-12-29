"""Create, list and revoke share links of Collections."""

from __future__ import annotations

import secrets
from datetime import timedelta

from sqlalchemy.sql.selectable import CTE
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.opaque_tokens import token_digest
from app.core.time import utcnow
from app.db.models import Collection, CollectionRole, ShareLink, User
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.identity import rbac, share
from app.schemas.sharing import CollectionShareCreate, CollectionShareRead

_TOKEN_BYTES = 32


def subtree(collection_id: int) -> CTE:
    """The live Collection and its live descendants, as ``id``."""
    tree = (
        select(col(Collection.id).label("id"))
        .where(Collection.id == collection_id, live(Collection))
        .cte(recursive=True)
    )
    return tree.union(
        select(col(Collection.id))
        .join(tree, col(Collection.parent_id) == tree.c.id)
        .where(live(Collection))
    )


def require_collection(
    session: Session, user: User, collection_id: int, role: CollectionRole
) -> Collection:
    collection = session.get(Collection, collection_id)
    if collection is None or collection.deleted_at is not None:
        raise OperationError("collection_not_found", kind=ErrorKind.NOT_FOUND)
    rbac.require_collection_role(session, user, collection_id, role)
    return collection


def _require_whole_subtree(session: Session, user: User, collection_id: int) -> None:
    editable = rbac.accessible_collection_ids_stmt(session, user, CollectionRole.EDIT)
    tree = subtree(collection_id)
    withheld = session.exec(
        select(tree.c.id).where(tree.c.id.not_in(editable)).limit(1)
    ).first()
    if withheld is not None:
        raise OperationError("subcollection_share_denied", kind=ErrorKind.FORBIDDEN)


def create(
    session: Session, user: User, collection_id: int, options: CollectionShareCreate
) -> tuple[ShareLink, str]:
    """Create a link, returning it with the raw token. Only its hash is stored."""
    require_collection(session, user, collection_id, CollectionRole.EDIT)
    if options.include_descendants:
        _require_whole_subtree(session, user, collection_id)
    token = secrets.token_urlsafe(_TOKEN_BYTES)
    link = ShareLink(
        collection_id=collection_id,
        token_hash=token_digest(token),
        expires_at=utcnow() + timedelta(days=options.expires_in_days),
        include_descendants=options.include_descendants,
        allow_download=options.allow_download,
        allow_requests=options.allow_requests,
        created_by=stored_id(user),
    )
    session.add(link)
    session.commit()
    session.refresh(link)
    return link, token


def list_links(
    session: Session, user: User, collection_id: int, *, limit: int
) -> list[ShareLink]:
    require_collection(session, user, collection_id, CollectionRole.VIEW)
    return list(
        session.exec(
            select(ShareLink)
            .where(
                ShareLink.collection_id == collection_id,
                col(ShareLink.revoked_at).is_(None),
            )
            .order_by(col(ShareLink.id).desc())
            .limit(limit)
        )
    )


def revoke(
    session: Session, user: User, collection_id: int, share_id: int
) -> ShareLink:
    require_collection(session, user, collection_id, CollectionRole.EDIT)
    link = session.get(ShareLink, share_id)
    if link is None or link.collection_id != collection_id:
        raise OperationError("share_not_found", kind=ErrorKind.NOT_FOUND)
    return share.revoke_share(session, link)


def to_read(link: ShareLink) -> CollectionShareRead:
    if link.collection_id is None:
        raise RuntimeError("share_link_without_collection")
    return CollectionShareRead(
        id=stored_id(link),
        collection_id=link.collection_id,
        expires_at=link.expires_at,
        include_descendants=link.include_descendants,
        allow_download=link.allow_download,
        allow_requests=link.allow_requests,
        access_count=link.access_count,
        created_at=link.created_at,
        is_active=share.is_active(link),
    )
