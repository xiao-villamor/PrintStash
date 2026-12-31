"""Adding a tag to the library, and removing one from all of it.

A tag has no owner: the rows of every account share it. Adding one takes EDIT on
some collection. Removing one edits every row that uses it, so it also takes
EDIT on the collection of each, in Trash too, where a restore would otherwise
bring the row back without its tag.
"""

from __future__ import annotations

from sqlalchemy import delete, literal, or_, union
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    CollectionTagLink,
    File,
    FileTagLink,
    Model,
    ModelTagLink,
    MultipartModel,
    MultipartModelTagLink,
    Tag,
    User,
)
from app.db.projections import content_changed
from app.db.transactions import begin_write, rollback_on_failure
from app.modules.identity import rbac
from app.modules.library import taxonomy


def create(session: Session, actor: User, name: str) -> Tag:
    """Add a tag that no row uses yet."""
    if not _edits_somewhere(session, actor):
        raise OperationError("tag_create_forbidden", kind=ErrorKind.FORBIDDEN)
    if taxonomy.find_tag(session, name) is not None:
        raise OperationError("tag_already_exists", kind=ErrorKind.CONFLICT)
    tag, created = taxonomy.add_tag(session, name)
    if not created:
        raise OperationError("tag_already_exists", kind=ErrorKind.CONFLICT)
    session.commit()
    session.refresh(tag)
    return tag


def remove(session: Session, actor: User, tag_id: int) -> None:
    """Take the tag off every row and put it in Trash.

    The actor's authority is read again once this holds the writer.
    """
    with rollback_on_failure(session):
        begin_write(session, immediate=True)
        tag = session.get(Tag, tag_id, with_for_update=True)
        if tag is None:
            raise OperationError("tag_not_found", kind=ErrorKind.NOT_FOUND)
        current = session.get(User, actor.id, populate_existing=True)
        if (
            current is None
            or not current.is_active
            or not _edits_somewhere(session, current)
            or _used_beyond(session, current, tag_id)
        ):
            raise OperationError("tag_delete_forbidden", kind=ErrorKind.FORBIDDEN)
        for link in (
            ModelTagLink,
            CollectionTagLink,
            FileTagLink,
            MultipartModelTagLink,
        ):
            session.execute(delete(link).where(col(link.tag_id) == tag_id))
        tag.deleted_at = utcnow()
        session.add(tag)
        content_changed(session, "tag", [tag_id])
        session.commit()


def _edits_somewhere(session: Session, actor: User) -> bool:
    if actor.is_superuser:
        return True
    editable = rbac.accessible_collection_ids_stmt(session, actor, CollectionRole.EDIT)
    return session.exec(editable.limit(1)).first() is not None


def _used_beyond(session: Session, actor: User, tag_id: int) -> bool:
    """Whether a row *actor* cannot edit uses the tag."""
    if actor.is_superuser:
        return False
    used_in = union(
        select(col(Model.collection_id))
        .join(ModelTagLink, col(ModelTagLink.model_id) == Model.id)
        .where(ModelTagLink.tag_id == tag_id),
        select(col(Model.collection_id))
        .join(File, col(File.model_id) == Model.id)
        .join(FileTagLink, col(FileTagLink.file_id) == File.id)
        .where(FileTagLink.tag_id == tag_id),
        select(col(MultipartModel.collection_id))
        .join(
            MultipartModelTagLink,
            col(MultipartModelTagLink.multipart_model_id) == MultipartModel.id,
        )
        .where(MultipartModelTagLink.tag_id == tag_id),
        select(col(CollectionTagLink.collection_id)).where(
            CollectionTagLink.tag_id == tag_id
        ),
    ).subquery()
    collection_id = used_in.c.collection_id
    live = rbac.accessible_collection_ids_stmt(session, actor, CollectionRole.EDIT)
    trashed = rbac.trashed_collection_ids_stmt(actor, CollectionRole.EDIT)
    beyond = select(literal(1)).where(
        or_(
            collection_id.is_(None),
            collection_id.not_in(live) & collection_id.not_in(trashed),
        )
    )
    return session.exec(beyond.limit(1)).first() is not None
