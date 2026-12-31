"""What the holder of a Collection link may see.

Every read starts at :func:`resolve` and stays inside
:attr:`SharedCollection.collection_ids`, which combines the linked tree with
what the link's creator can still view. Access is therefore re-decided on each
request: revoking a grant, deactivating the creator, or trashing or moving a
Model takes it out of the link at once. Every refusal is the same 404.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import NotNullable, func, literal, or_, tuple_
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import SelectOfScalar

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.opaque_tokens import token_digest
from app.db.models import (
    SENTINEL_MODEL_HASH,
    Collection,
    CollectionRole,
    File,
    Metadata,
    Model,
    ShareLink,
    SystemConfig,
    User,
)
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.db.text_search import contains_text
from app.modules.derivatives.policy import render_appearance
from app.modules.identity import rbac, share
from app.modules.library.design_versions import SLICED_TYPES
from app.modules.library.model_views.viewer_meshes import viewer_mesh_versions
from app.modules.media.sliced_gcode import is_sliced_filename
from app.modules.storage.collection_images import cover_filename
from app.schemas.collection_covers import ModelsCover, custom_cover_adapter
from app.schemas.sharing import (
    SharedCollectionRead,
    SharedCover,
    SharedFileRead,
    SharedImageCover,
    SharedModelPage,
    SharedModelRead,
    SharedModelsCover,
    SharedModelSummary,
)

from .collection_links import subtree
from .references import LinkReferences, ReferenceKind

_IMAGE = r"[0-9a-f]{64}\.(?:png|jpe?g|gif|webp)"
_COLLECTION_IMAGE = re.compile(rf"/api/v1/collections/\d+/images/({_IMAGE})")


def _not_found() -> OperationError:
    return OperationError("not_found", kind=ErrorKind.NOT_FOUND)


@dataclass(frozen=True)
class SharedCollection:
    link: ShareLink
    collection: Collection
    collection_ids: SelectOfScalar[int]
    references: LinkReferences


@dataclass(frozen=True)
class SharedThumbnail:
    """The one image of a shared Model: its own cover, or an Artifact's."""

    model: Model
    file_id: int | None


def resolve(session: Session, token: str) -> SharedCollection:
    link = session.exec(
        select(ShareLink).where(ShareLink.token_hash == token_digest(token))
    ).first()
    if link is None or link.collection_id is None or not share.is_active(link):
        raise _not_found()
    creator = session.get(User, link.created_by) if link.created_by else None
    collection = session.get(Collection, link.collection_id)
    if (
        creator is None
        or not creator.is_active
        or creator.deleted_at is not None
        or collection is None
        or collection.deleted_at is not None
        or not rbac.role_allows(
            rbac.effective_collection_role(session, creator, link.collection_id),
            CollectionRole.VIEW,
        )
    ):
        raise _not_found()
    return SharedCollection(
        link=link,
        collection=collection,
        collection_ids=_visible_collections(session, link, creator),
        references=LinkReferences(stored_id(link)),
    )


def _visible_collections(
    session: Session, link: ShareLink, creator: User
) -> SelectOfScalar[int]:
    if link.collection_id is None:
        raise RuntimeError("share_link_without_collection")
    if not link.include_descendants:
        return select(NotNullable(col(Collection.id))).where(
            Collection.id == link.collection_id, live(Collection)
        )
    tree = subtree(link.collection_id)
    if creator.is_superuser:
        return select(tree.c.id)
    return select(tree.c.id).where(
        tree.c.id.in_(rbac.accessible_collection_ids_stmt(session, creator))
    )


def _shared_models(shared: SharedCollection):
    return (
        live(Model),
        col(Model.hash) != SENTINEL_MODEL_HASH,
        col(Model.collection_id).in_(shared.collection_ids),
    )


def describe(
    session: Session, shared: SharedCollection, *, root: str
) -> SharedCollectionRead:
    readme = shared.collection.readme
    return SharedCollectionRead(
        name=shared.collection.name,
        readme=readme and _COLLECTION_IMAGE.sub(rf"{root}/images/\1", readme),
        cover=_cover(session, shared, root=root),
        allow_download=shared.link.allow_download,
        allow_requests=shared.link.allow_requests,
        request_retention_days=settings.print_request_retention_days,
    )


def _cover(
    session: Session, shared: SharedCollection, *, root: str
) -> SharedCover | None:
    saved = shared.collection.cover_selection
    if saved is None:
        return None
    selection = custom_cover_adapter.validate_python(saved)
    if not isinstance(selection, ModelsCover):
        return SharedImageCover(kind="image", url=f"{root}/images/{selection.filename}")
    inside = set(
        session.exec(
            select(Model.id).where(
                col(Model.id).in_(selection.model_ids), *_shared_models(shared)
            )
        )
    )
    refs = [
        shared.references.seal(ReferenceKind.MODEL, model_id)
        for model_id in selection.model_ids
        if model_id in inside
    ]
    return SharedModelsCover(kind="models", model_refs=refs) if refs else None


def image_name(shared: SharedCollection, name: str) -> str:
    """*name*, when it is the Collection's cover or its readme shows it."""
    shown = set(_COLLECTION_IMAGE.findall(shared.collection.readme or ""))
    if name not in shown and name != cover_filename(shared.collection):
        raise _not_found()
    return name


def list_models(
    session: Session,
    shared: SharedCollection,
    *,
    search: str | None,
    cursor: str | None,
    limit: int,
) -> SharedModelPage:
    order = func.lower(col(Model.name))
    query = (
        select(
            NotNullable(col(Model.id)),
            col(Model.name),
            order,
            or_(
                col(Model.cover_filename).is_not(None), col(File.id).is_not(None)
            ).label("pictured"),
        )
        .outerjoin(File, _automatic_thumbnail())
        .where(*_shared_models(shared))
    )
    if search:
        query = query.where(contains_text(col(Model.name), search))
    if cursor is not None:
        name, identity = shared.references.open_position(cursor)
        query = query.where(
            tuple_(order, col(Model.id)) > tuple_(literal(name), literal(identity))
        )
    rows = session.exec(query.order_by(order, col(Model.id)).limit(limit + 1)).all()
    page = rows[:limit]
    return SharedModelPage(
        items=[
            SharedModelSummary(
                ref=shared.references.seal(ReferenceKind.MODEL, model_id),
                name=name,
                has_thumbnail=bool(pictured),
            )
            for model_id, name, _, pictured in page
        ],
        next_cursor=shared.references.seal_position(page[-1][2], page[-1][0])
        if len(rows) > limit
        else None,
    )


def _automatic_thumbnail():
    return (
        (col(File.id) == col(Model.thumbnail_file_id))
        & (col(File.design_version_id) == col(Model.active_design_version_id))
        & live(File)
    )


def model(session: Session, shared: SharedCollection, reference: str) -> Model:
    model_id = shared.references.open(ReferenceKind.MODEL, reference)
    found = session.exec(
        select(Model).where(Model.id == model_id, *_shared_models(shared))
    ).first()
    if found is None:
        raise _not_found()
    return found


def model_detail(
    session: Session, shared: SharedCollection, reference: str
) -> SharedModelRead:
    found = model(session, shared, reference)
    versions = viewer_mesh_versions(session, stored_id(found))
    rows = session.exec(
        select(File, Metadata)
        .outerjoin(Metadata, col(Metadata.file_id) == File.id)
        .where(File.model_id == stored_id(found), *_shared_files(found))
        .order_by(col(File.version), col(File.id))
    ).all()
    return SharedModelRead(
        ref=reference,
        name=found.name,
        description=found.description,
        has_thumbnail=thumbnail(session, found) is not None,
        files=[
            SharedFileRead(
                ref=shared.references.seal(ReferenceKind.FILE, stored_id(file)),
                original_filename=file.original_filename,
                file_type=file.file_type,
                size_bytes=file.size_bytes,
                bbox_x_mm=facts.bbox_x_mm if facts else None,
                bbox_y_mm=facts.bbox_y_mm if facts else None,
                bbox_z_mm=facts.bbox_z_mm if facts else None,
                triangle_count=facts.triangle_count if facts else None,
                viewer_mesh_version=versions.get(stored_id(file)),
            )
            for file, facts in rows
            if not is_sliced_filename(file.original_filename)
        ],
        preview_look=render_appearance(session.get(SystemConfig, 1)).look,
    )


def _shared_files(found: Model):
    """Design files of the active version. Sliced files carry printer settings."""
    return (
        live(File),
        col(File.design_version_id) == found.active_design_version_id,
        col(File.file_type).not_in(SLICED_TYPES),
    )


def file(session: Session, shared: SharedCollection, reference: str) -> File:
    file_id = shared.references.open(ReferenceKind.FILE, reference)
    row = session.exec(
        select(File, Model)
        .join(Model, col(Model.id) == File.model_id)
        .where(File.id == file_id, *_shared_models(shared))
    ).first()
    if row is None:
        raise _not_found()
    found, owner = row
    if (
        found.deleted_at is not None
        or found.design_version_id != owner.active_design_version_id
        or found.file_type in SLICED_TYPES
        or is_sliced_filename(found.original_filename)
    ):
        raise _not_found()
    return found


def thumbnail(session: Session, found: Model) -> SharedThumbnail | None:
    if found.cover_filename is not None:
        return SharedThumbnail(found, None)
    file_id = session.exec(
        select(File.id)
        .join(Model, _automatic_thumbnail())
        .where(Model.id == stored_id(found))
    ).first()
    return None if file_id is None else SharedThumbnail(found, file_id)
