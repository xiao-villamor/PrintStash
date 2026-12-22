"""Collections (hierarchical) and tags (flat) — browse, create, delete.

List endpoints batch their model counts into a single grouped query; the
single-row helper (`_collection_model_count`) remains for the
create/move/delete paths that only touch one row.
"""

from __future__ import annotations

import hashlib
import re
from typing import List, Optional

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from fastapi import (
    File as FileParam,
)
from sqlalchemy import func
from sqlalchemy import select as sa_select
from sqlmodel import Session, col, delete, select

from app.api.artifact_responses import serve_stored_file
from app.api.command_actor import CommandActor, command_session, require_command_writer
from app.api.command_execution import bounded_command
from app.api.edit_preconditions import edit_precondition
from app.core.config import settings
from app.core.http import get_or_404
from app.core.security import (
    ApiKeyOperation,
    allow_scoped_api_key,
    require_auth,
    require_superuser,
    require_user,
)
from app.core.time import utcnow
from app.db.models import (
    Collection,
    CollectionPermission,
    CollectionRole,
    CollectionTagLink,
    Document,
    FileTagLink,
    Model,
    ModelTagLink,
    MultipartModel,
    MultipartModelTagLink,
    Tag,
    User,
)
from app.db.projections import content_changed
from app.db.scopes import live
from app.db.session import get_session
from app.modules.derivatives import repair
from app.modules.identity import rbac
from app.modules.library import (
    collection_covers,
    collection_tree,
    library_search,
    taxonomy,
    trash,
)
from app.modules.library.edit_preconditions import EditKind, etag
from app.modules.library.edit_preconditions import claim as claim_edit
from app.modules.library.model_views.trash import list_trashed_collections
from app.modules.storage.storage_backend.contracts import StorageCollisionError
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_deletion import (
    cleanup_status,
    finish_scoped_storage_deletions,
)
from app.modules.storage.storage_ownership import (
    UnsafeStorageDeleteError,
    abandon_publication,
    adopt_publication,
    prepare_bytes,
)
from app.schemas.collection_covers import (
    AutomaticCover,
    CollectionCover,
    ImageCover,
    ModelsCover,
)
from app.schemas.editing import EditingBase, EditPrecondition
from app.schemas.models import (
    CollectionCreate,
    CollectionImageUpload,
    CollectionLookupRead,
    CollectionMove,
    CollectionPage,
    CollectionPermissionBulkGrant,
    CollectionPermissionRead,
    CollectionPermissionUpdate,
    CollectionRead,
    CollectionReadmeRead,
    CollectionReadmeUpdate,
    CollectionTrashPurgeRead,
    TagCreate,
    TagRead,
    TagSetUpdate,
    TrashedCollectionRead,
)

# Raster image formats only — no SVG (script-capable) — keeps readme images
# safe to serve inline. Maps extension -> media type.
_IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
# Server-generated image names are sha256 + a whitelisted extension; this guards
# the serve path against traversal / arbitrary key reads.
_IMAGE_NAME_RE = re.compile(r"^[0-9a-f]{64}\.(png|jpe?g|gif|webp)$")

router = APIRouter(tags=["taxonomy"])


def _collection_read(
    session: Session,
    current_user: User,
    collection: Collection,
    *,
    model_count: int,
) -> CollectionRead:
    tags = collection_tree.collection_tags(
        session, [collection.id] if collection.id is not None else []
    )
    return CollectionRead(
        id=collection.id,  # type: ignore[arg-type]
        name=collection.name,
        slug=collection.slug,
        path=collection.path,
        parent_id=collection.parent_id,
        model_count=model_count,
        effective_role=rbac.effective_collection_role(
            session, current_user, collection.id
        ),
        tags=tags.get(collection.id or 0, []),
        has_readme=bool(collection.readme),
        has_custom_cover=collection.cover_selection is not None,
        edit_epoch=collection.edit_epoch,
        edit_version=collection.edit_version,
    )


def _claimed_collection(
    session: Session,
    actor: User,
    collection_id: int,
    precondition: EditPrecondition,
    role: CollectionRole,
) -> Collection:
    """The Collection *actor* is about to edit, its version already advanced.

    The caller ends the edit with ``_finish_edit``.
    """
    collection = get_or_404(session, Collection, collection_id, "collection_not_found")
    if collection.deleted_at is not None:
        raise HTTPException(status_code=404, detail="collection_not_found")
    rbac.require_collection_role(session, actor, collection_id, role)
    claim_edit(session, actor, collection, precondition, role=role)
    return collection


def _finish_edit(session: Session, collection: Collection, *, changed: bool) -> None:
    """Store a claimed edit, or give its version back when it changed nothing."""
    if changed:
        session.commit()
    else:
        session.rollback()
    session.refresh(collection)


def _collection_etag(collection_id: int, base: EditingBase) -> str:
    return etag(EditKind.COLLECTION, collection_id, base.edit_version, base.edit_epoch)


# ---------------------------------------------------------------------------
# Collections
# ---------------------------------------------------------------------------


def _collection_model_count(session: Session, path: str, user: User) -> int:
    matching_cat_ids = select(Collection.id).where(
        (Collection.path == path) | (Collection.path.startswith(path + "/"))
    )
    if not user.is_superuser:
        matching_cat_ids = matching_cat_ids.where(
            Collection.id.in_(rbac.accessible_collection_ids_stmt(session, user))  # type: ignore[union-attr]
        )
    count = session.exec(
        select(func.count(Model.id)).where(
            live(Model),
            Model.collection_id.in_(matching_cat_ids),
        )
    ).one()
    return int(count or 0)


@router.get(
    "/collections/children",
    response_model=CollectionPage,
    summary="Page through a collection's children, or the caller's root collections",
)
def list_collection_children(
    parent_id: Optional[int] = Query(None),
    cursor: Optional[str] = Query(None),
    limit: int = Query(200, ge=1, le=collection_tree.CHILDREN_LIMIT_MAX),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> CollectionPage:
    return collection_tree.children(
        session, current_user, parent_id=parent_id, cursor=cursor, limit=limit
    )


@router.get(
    "/collections/lookup",
    response_model=CollectionLookupRead,
    summary="Find a collection by path or id, with its visible ancestors",
)
@allow_scoped_api_key(ApiKeyOperation.READ)
def lookup_collection(
    path: Optional[str] = Query(None, min_length=1, max_length=512),
    collection_id: Optional[int] = Query(None, alias="id", ge=1),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> CollectionLookupRead:
    if path is not None and collection_id is not None:
        raise HTTPException(
            status_code=422, detail="collection_lookup_requires_path_or_id"
        )
    if path is not None:
        return collection_tree.lookup(session, current_user, path)
    if collection_id is not None:
        return collection_tree.lookup_by_id(session, current_user, collection_id)
    raise HTTPException(status_code=422, detail="collection_lookup_requires_path_or_id")


@router.get(
    "/collections/search",
    response_model=CollectionPage,
    summary="Search collections by name, at a minimum role",
)
@allow_scoped_api_key(ApiKeyOperation.READ)
def search_collections(
    q: str = Query("", max_length=128),
    min_role: CollectionRole = Query(CollectionRole.VIEW),
    cursor: Optional[str] = Query(None),
    limit: int = Query(20, ge=1, le=collection_tree.SEARCH_LIMIT_MAX),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> CollectionPage:
    return collection_tree.search(
        session,
        current_user,
        query=q,
        minimum=min_role,
        cursor=cursor,
        limit=limit,
    )


@router.get(
    "/collections",
    response_model=List[CollectionRead],
    summary="List all collections with model counts",
    description=(
        "Returns the whole tree. Deprecated: use /collections/children, "
        "/collections/lookup and /collections/search; removal is planned for 0.16."
    ),
    deprecated=True,
)
def list_collections(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> List[CollectionRead]:
    # A fixed number of statements, none binding a parameter per collection:
    # the visible set is one subquery every other read filters by (#295).
    visible = rbac.accessible_collection_ids_stmt(session, current_user)
    rows = session.execute(
        sa_select(
            Collection.id,
            Collection.name,
            Collection.slug,
            Collection.path,
            Collection.parent_id,
            # Only whether a readme exists; the text can be large.
            func.coalesce(func.length(Collection.readme), 0) > 0,
            col(Collection.cover_selection).is_not(None),
            Collection.edit_epoch,
            Collection.edit_version,
        )
        .where(Collection.id.in_(visible))  # type: ignore[union-attr]
        .order_by(Collection.path)
    ).all()
    direct_counts: dict[int, int] = dict(
        session.exec(
            select(Model.collection_id, func.count(Model.id))
            .where(live(Model), Model.collection_id.in_(visible))  # type: ignore[union-attr]
            .group_by(Model.collection_id)
        ).all()
    )
    totals = taxonomy.subtree_totals(
        {row.path: direct_counts.get(row.id, 0) for row in rows}
    )
    roles = rbac.effective_roles_for_paths(
        session, current_user, ((row.id, row.path) for row in rows)
    )
    tags_by_collection = collection_tree.collection_tags(session, visible)
    return [
        CollectionRead(
            id=cid,
            name=name,
            slug=slug,
            path=path,
            parent_id=parent_id,
            model_count=totals[path],
            effective_role=roles[cid],
            tags=tags_by_collection.get(cid, []),
            has_readme=has_readme,
            has_custom_cover=has_custom_cover,
            edit_epoch=edit_epoch,
            edit_version=edit_version,
        )
        for (
            cid,
            name,
            slug,
            path,
            parent_id,
            has_readme,
            has_custom_cover,
            edit_epoch,
            edit_version,
        ) in rows
    ]


def _require_live_parent(parent: Collection) -> None:
    """A destination in the Trash is absent: a child would block its purge."""
    if parent.deleted_at is not None:
        raise HTTPException(status_code=404, detail="parent_not_found")


@router.post(
    "/collections",
    response_model=CollectionRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_auth)],
    summary="Create a new collection",
)
def create_collection(
    payload: CollectionCreate,
    current_user: User = Depends(require_user),
    _: None = Depends(require_auth),
    session: Session = Depends(get_session),
) -> CollectionRead:
    name = payload.name.strip()
    parent: Collection | None = None
    if payload.parent_id is not None:
        parent = get_or_404(session, Collection, payload.parent_id, "parent_not_found")
        _require_live_parent(parent)
        rbac.require_collection_role(
            session, current_user, parent.id, CollectionRole.ADMIN
        )
    elif not current_user.is_superuser:
        raise HTTPException(status_code=403, detail="root_collection_admin_required")

    if "/" in name and parent is None:
        collection = taxonomy.resolve_or_create_collection_in_transaction(session, name)
        if collection is None:
            raise HTTPException(status_code=400, detail="collection_name_required")
    elif taxonomy.collection_named(
        session, parent.id if parent else None, name, in_trash=False
    ):
        raise HTTPException(status_code=409, detail="collection_already_exists")
    else:
        collection = taxonomy.place_collection(session, parent, name)
    session.commit()
    session.refresh(collection)
    return _collection_read(
        session,
        current_user,
        collection,
        model_count=_collection_model_count(session, collection.path, current_user),
    )


@router.patch(
    "/collections/{collection_id}",
    response_model=CollectionRead,
    dependencies=[Depends(require_auth)],
    summary="Move or rename a collection",
)
def move_collection(
    collection_id: int,
    response: Response,
    payload: CollectionMove,
    current_user: User = Depends(require_user),
    _: None = Depends(require_auth),
    session: Session = Depends(get_session),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> CollectionRead:
    col = _claimed_collection(
        session, current_user, collection_id, precondition, CollectionRole.ADMIN
    )

    moving = (
        "parent_id" in payload.model_fields_set and payload.parent_id != col.parent_id
    )
    new_parent_id = (
        payload.parent_id if "parent_id" in payload.model_fields_set else col.parent_id
    )
    new_name = payload.name.strip() if payload.name is not None else col.name
    if not new_name:
        raise HTTPException(status_code=422, detail="collection_name_required")
    parent: Collection | None = None
    if new_parent_id is not None:
        parent = get_or_404(session, Collection, new_parent_id, "parent_not_found")
        if moving:
            _require_live_parent(parent)
            rbac.require_collection_role(
                session, current_user, parent.id, CollectionRole.ADMIN
            )
        if parent.path == col.path or parent.path.startswith(col.path + "/"):
            raise HTTPException(status_code=400, detail="circular_reference")
    elif moving and not current_user.is_superuser:
        raise HTTPException(status_code=403, detail="root_collection_admin_required")

    changed = moving or new_name != col.name
    if changed:
        taxonomy.move_collection(session, col, parent=parent, name=new_name)
    _finish_edit(session, col, changed=changed)
    result = _collection_read(
        session,
        current_user,
        col,
        model_count=_collection_model_count(session, col.path, current_user),
    )
    response.headers["ETag"] = _collection_etag(collection_id, result)
    return result


@router.put(
    "/collections/{collection_id}/tags",
    response_model=CollectionRead,
    dependencies=[Depends(require_auth)],
    summary="Replace a collection's direct tags",
)
def replace_collection_tags(
    collection_id: int,
    response: Response,
    payload: TagSetUpdate,
    current_user: User = Depends(require_user),
    _: None = Depends(require_auth),
    session: Session = Depends(get_session),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> CollectionRead:
    collection = _claimed_collection(
        session, current_user, collection_id, precondition, CollectionRole.EDIT
    )

    linked = session.exec(
        select(CollectionTagLink.tag_id).where(
            CollectionTagLink.collection_id == collection_id
        )
    ).all()
    tags = taxonomy.resolve_or_create_tags_in_transaction(session, payload.tags)
    changed = set(linked) != {tag.id for tag in tags}
    if changed:
        session.exec(
            delete(CollectionTagLink).where(
                CollectionTagLink.collection_id == collection_id
            )
        )
        for tag in tags:
            session.add(CollectionTagLink(collection_id=collection_id, tag_id=tag.id))
        content_changed(session, "collection", [collection_id])
    _finish_edit(session, collection, changed=changed)
    result = _collection_read(
        session,
        current_user,
        collection,
        model_count=_collection_model_count(session, collection.path, current_user),
    )
    response.headers["ETag"] = _collection_etag(collection_id, result)
    return result


@router.get(
    "/collections/{collection_id}/cover",
    response_model=CollectionCover,
    summary="Read a collection's cover selection",
)
def get_collection_cover(
    collection_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> CollectionCover:
    collection = get_or_404(session, Collection, collection_id, "collection_not_found")
    rbac.require_collection_role(
        session, current_user, collection_id, CollectionRole.EDIT
    )
    return collection_covers.read_cover(
        session, current_user, collection.path, collection.cover_selection
    )


@router.put(
    "/collections/{collection_id}/cover",
    response_model=CollectionCover,
    dependencies=[Depends(require_auth)],
    summary="Set a collection's cover selection",
)
def set_collection_cover(
    collection_id: int,
    response: Response,
    payload: CollectionCover,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> CollectionCover:
    collection = get_or_404(session, Collection, collection_id, "collection_not_found")
    rbac.require_collection_role(
        session, current_user, collection_id, CollectionRole.EDIT
    )
    if isinstance(payload, ImageCover):
        backend = get_backend()
        if not backend.exists(
            backend.collection_image_key(collection_id, payload.filename)
        ):
            raise HTTPException(status_code=404, detail="image_not_found")
    if isinstance(
        payload, ModelsCover
    ) and payload.model_ids != collection_covers.eligible_model_ids(
        session, current_user, collection.path, payload.model_ids
    ):
        raise HTTPException(
            status_code=422, detail="collection_cover_models_unavailable"
        )

    selection = None if isinstance(payload, AutomaticCover) else payload.model_dump()
    collection = _claimed_collection(
        session, current_user, collection_id, precondition, CollectionRole.EDIT
    )
    changed = selection != collection.cover_selection
    if changed:
        collection.cover_selection = selection
        collection.updated_by = current_user.id
        session.add(collection)
        content_changed(session, "collection", [collection_id])
    _finish_edit(session, collection, changed=changed)
    response.headers["ETag"] = _collection_etag(
        collection_id, EditingBase.model_validate(collection, from_attributes=True)
    )
    return payload


@router.post(
    "/collections/{collection_id}/thumbnails/regenerate",
    status_code=202,
    dependencies=[Depends(require_auth)],
    summary="Recreate model thumbnails in this collection",
)
def regenerate_collection_thumbnails(
    collection_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict[str, int]:
    if not session.exec(
        select(Collection.id).where(Collection.id == collection_id, live(Collection))
    ).first():
        raise HTTPException(status_code=404, detail="collection_not_found")
    rbac.require_collection_role(
        session, current_user, collection_id, CollectionRole.EDIT
    )
    return {"queued": repair.request_collection_thumbnails(session, collection_id)}


@router.get(
    "/collections/{collection_id}/readme",
    response_model=CollectionReadmeRead,
    summary="Get a collection's markdown landing page",
)
def get_collection_readme(
    collection_id: int,
    response: Response,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> CollectionReadmeRead:
    col = get_or_404(session, Collection, collection_id, "collection_not_found")
    rbac.require_collection_role(session, current_user, col.id, CollectionRole.VIEW)
    result = CollectionReadmeRead.model_validate(col, from_attributes=True)
    response.headers["ETag"] = _collection_etag(collection_id, result)
    return result


@router.put(
    "/collections/{collection_id}/readme",
    response_model=CollectionReadmeRead,
    dependencies=[Depends(require_auth)],
    summary="Set a collection's markdown landing page",
)
def set_collection_readme(
    collection_id: int,
    response: Response,
    payload: CollectionReadmeUpdate,
    current_user: User = Depends(require_user),
    _: None = Depends(require_auth),
    session: Session = Depends(get_session),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> CollectionReadmeRead:
    col = _claimed_collection(
        session, current_user, collection_id, precondition, CollectionRole.EDIT
    )
    readme = payload.readme or None  # store empty as NULL
    changed = readme != col.readme
    if changed:
        col.readme = readme
        col.updated_by = current_user.id
        session.add(col)
        content_changed(session, "collection", [col.id])
    _finish_edit(session, col, changed=changed)
    result = CollectionReadmeRead.model_validate(col, from_attributes=True)
    response.headers["ETag"] = _collection_etag(collection_id, result)
    return result


@router.post(
    "/collections/{collection_id}/images",
    response_model=CollectionImageUpload,
    status_code=status.HTTP_201_CREATED,
    summary="Upload an image for a collection",
)
@bounded_command
def upload_collection_image(
    collection_id: int,
    file: UploadFile = FileParam(..., description="A PNG/JPEG/GIF/WebP image"),
    actor: CommandActor = Depends(require_command_writer),
) -> CollectionImageUpload:
    with command_session(actor) as (session, current_user):
        col = get_or_404(session, Collection, collection_id, "collection_not_found")
        rbac.require_collection_role(session, current_user, col.id, CollectionRole.EDIT)

        ext = (
            ("." + (file.filename or "").rsplit(".", 1)[-1].lower())
            if "." in (file.filename or "")
            else ""
        )
        media_type = _IMAGE_TYPES.get(ext)
        if media_type is None:
            raise HTTPException(status_code=400, detail="unsupported_image_type")

        # Readme images are read fully into memory to hash — bound that with a 10MB
        # cap (well under the model-upload cap). Check the declared size first so an
        # oversized upload is rejected before it's buffered.
        image_cap = min(10 * 1024 * 1024, settings.max_upload_bytes)
        if file.size is not None and file.size > image_cap:
            raise HTTPException(status_code=413, detail="upload_too_large")
        data = file.file.read(image_cap + 1)
        if not data:
            raise HTTPException(status_code=400, detail="empty_file")
        if len(data) > image_cap:
            raise HTTPException(status_code=413, detail="upload_too_large")

        name = f"{hashlib.sha256(data).hexdigest()}{'.jpg' if ext == '.jpeg' else ext}"
        backend = get_backend()
        key = backend.collection_image_key(col.id, name)
        candidate = None
        try:
            candidate = prepare_bytes(
                session,
                backend,
                key,
                data,
                object_kind="collection_image",
            )
            session.flush()
            adopt_publication(session, candidate)
            session.commit()
        except StorageCollisionError as exc:
            session.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="storage_destination_exists",
            ) from exc
        except Exception:
            session.rollback()
            if candidate is not None and abandon_publication(session, candidate):
                backend.rollback_create(candidate.receipt)
            raise
        return CollectionImageUpload(
            url=collection_covers.image_url(collection_id, name)
        )


@router.get(
    "/collections/{collection_id}/images/{name}",
    summary="Serve a collection image",
)
def get_collection_image(
    collection_id: int,
    name: str,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    if not _IMAGE_NAME_RE.match(name):
        raise HTTPException(status_code=404, detail="image_not_found")
    col = get_or_404(session, Collection, collection_id, "collection_not_found")
    rbac.require_collection_role(session, current_user, col.id, CollectionRole.VIEW)
    backend = get_backend()
    key = backend.collection_image_key(col.id, name)
    if not backend.exists(key):
        raise HTTPException(status_code=404, detail="image_not_found")
    media_type = _IMAGE_TYPES[f".{name.rsplit('.', 1)[-1]}"]
    return serve_stored_file(
        key,
        name,
        media_type,
        headers={
            "Cache-Control": "public, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/collections/trash",
    response_model=List[TrashedCollectionRead],
    dependencies=[Depends(require_auth)],
    summary="List collections in the Trash",
    description=(
        "Trashed collections whose parent is live, for users who administer "
        "them. Trashed descendants are restored or purged with their parent."
    ),
)
def list_collection_trash(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> List[TrashedCollectionRead]:
    return list_trashed_collections(
        session,
        current_user,
        limit=limit,
        offset=offset,
        retention_days=int(settings.trash_retention_days),
    )


def _trashed_collection(session: Session, user: User, collection_id: int) -> Collection:
    """A trashed collection *user* administers; a live one is not in the Trash."""
    row = get_or_404(session, Collection, collection_id, "collection_not_found")
    roles = rbac.trashed_collection_roles(session, user, [row])
    if not rbac.role_allows(roles.get(collection_id), CollectionRole.ADMIN):
        raise HTTPException(status_code=403, detail="collection_permission_denied")
    if row.deleted_at is None:
        raise HTTPException(status_code=400, detail="collection_not_in_trash")
    return row


@router.post(
    "/collections/{collection_id}/restore",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    dependencies=[Depends(require_auth)],
    summary="Restore a collection from the Trash",
    description=(
        "Restores the collection and the descendants trashed with it. Refused "
        "with 409 while its parent is trashed or a live sibling holds its name."
    ),
)
def restore_collection(
    collection_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> Response:
    row = _trashed_collection(session, current_user, collection_id)
    try:
        trash.restore_collection(session, row)
    except trash.PurgeConflictError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    session.commit()
    return Response(status_code=204)


@router.delete(
    "/collections/{collection_id}/purge",
    response_model=CollectionTrashPurgeRead,
    dependencies=[Depends(require_auth)],
    summary="Permanently delete a collection from the Trash",
    description=(
        "Purges the collection and its trashed descendants. Refused with a "
        "specific 409 while an active import, a live row or an External "
        "Library still uses one of them."
    ),
)
def purge_collection(
    collection_id: int,
    confirm_storage_risk: bool = Query(False),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> CollectionTrashPurgeRead:
    row = _trashed_collection(session, current_user, collection_id)
    try:
        purged, intent_ids = trash.hard_delete_collection_tree(
            session, row, confirm_storage_risk=confirm_storage_risk
        )
        session.commit()
    except trash.StorageRiskConfirmationRequired as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    except trash.PurgeConflictError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except UnsafeStorageDeleteError as exc:
        session.rollback()
        raise HTTPException(
            status_code=409, detail="storage_ownership_unverified"
        ) from exc
    result = finish_scoped_storage_deletions(intent_ids)
    return CollectionTrashPurgeRead(
        purged_collection_ids=purged,
        purged_count=len(purged),
        storage_completed=result.completed,
        storage_pending=result.pending,
        storage_blocked=result.blocked,
        storage_cleanup_status=cleanup_status(result),
    )


@router.delete(
    "/collections/{collection_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    dependencies=[Depends(require_auth)],
    summary="Delete a collection",
)
def delete_collection(
    collection_id: int,
    recursive: bool = Query(False),
    current_user: User = Depends(require_user),
    _: None = Depends(require_auth),
    session: Session = Depends(get_session),
) -> Response:
    cat = get_or_404(session, Collection, collection_id, "collection_not_found")
    rbac.require_collection_role(session, current_user, cat.id, CollectionRole.ADMIN)
    now = utcnow()
    tree_ids = select(Collection.id).where(
        (Collection.path == cat.path) | Collection.path.startswith(cat.path + "/")
    )
    # Multipart Models are independent rows that reference their collection.
    # Both paths fail closed on one, and the check precedes every mutation
    # below so a conflict leaves collections and Models untouched.
    if session.exec(
        select(func.count(MultipartModel.id)).where(
            MultipartModel.collection_id.in_(tree_ids)  # type: ignore[union-attr]
        )
    ).one():
        raise HTTPException(status_code=409, detail="collection_has_models")
    # A live library document left in a trashed collection is listed nowhere
    # and blocks the collection's purge, so it never stays behind.
    documents_in_tree = session.exec(
        select(Document).where(
            live(Document),
            col(Document.collection_id).in_(tree_ids),
        )
    ).all()

    if recursive:
        descendants = session.exec(
            select(Collection).where(
                Collection.path.startswith(cat.path + "/"),  # type: ignore[union-attr]
                live(Collection),
            )
        ).all()
        affected_ids = [cat.id] + [d.id for d in descendants]
        for desc in descendants:
            desc.deleted_at = now
            session.add(desc)
        # Models in the deleted tree go to the trash, detached from their
        # (now-deleted) collection so restoring lands them in All Models.
        models_in_tree = session.exec(
            select(Model).where(live(Model), Model.collection_id.in_(affected_ids))
        ).all()
        # Use the shared trash seam so external-library files receive durable
        # discovery tombstones and cannot reappear on the next scan.
        trash.soft_delete_models(session, models_in_tree)
        for m in models_in_tree:
            m.collection_id = None
            session.add(m)
        # Documents follow the same rule as Models.
        for document in documents_in_tree:
            document.deleted_at = now
            document.deleted_by = current_user.id
            document.collection_id = None
            session.add(document)
        content_changed(session, "document", [d.id for d in documents_in_tree])
    else:
        if session.exec(
            select(Collection).where(
                Collection.parent_id == collection_id,
                live(Collection),  # soft-deleted children must not block the parent
            )
        ).first():
            raise HTTPException(status_code=409, detail="collection_has_children")
        if _collection_model_count(session, cat.path, current_user):
            raise HTTPException(status_code=409, detail="collection_has_models")
        if documents_in_tree:
            raise HTTPException(status_code=409, detail="collection_has_documents")

    cat.deleted_at = now
    session.add(cat)
    content_changed(session, "collection", [cat.id])
    session.commit()
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------


@router.get(
    "/tags",
    response_model=List[TagRead],
    summary="List all tags with model counts",
)
def list_tags(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> List[TagRead]:
    tags = session.exec(
        select(Tag).where(live(Tag)).order_by(Tag.name)  # type: ignore[union-attr]
    ).all()
    if current_user.is_superuser:
        visible = None
        accessible_multipart_ids = select(MultipartModel.id).where(live(MultipartModel))
    else:
        # A subquery, never the id set bound one parameter per collection.
        visible = rbac.accessible_collection_ids_stmt(session, current_user)
        accessible_multipart_ids = select(MultipartModel.id).where(
            live(MultipartModel),
            MultipartModel.collection_id.in_(visible),  # type: ignore[union-attr]
        )
    counts = dict(
        session.exec(library_search.accessible_tag_counts_stmt(visible)).all()
    )
    multipart_counts = dict(
        session.exec(
            select(
                MultipartModelTagLink.tag_id,
                func.count(func.distinct(MultipartModelTagLink.multipart_model_id)),
            )
            .where(
                MultipartModelTagLink.multipart_model_id.in_(accessible_multipart_ids)
            )  # type: ignore[union-attr]
            .group_by(MultipartModelTagLink.tag_id)
        ).all()
    )
    return [
        TagRead(
            id=t.id,
            name=t.name,
            slug=t.slug,
            model_count=counts.get(t.id, 0),
            multipart_model_count=multipart_counts.get(t.id, 0),
        )
        for t in tags
    ]


@router.post(
    "/tags",
    response_model=TagRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_auth)],
    summary="Create a new tag",
)
def create_tag(
    payload: TagCreate,
    _: None = Depends(require_auth),
    session: Session = Depends(get_session),
) -> TagRead:
    slug = taxonomy.tag_slug(payload.name)
    if session.exec(select(Tag).where(Tag.slug == slug)).first():
        raise HTTPException(status_code=409, detail="tag_already_exists")

    tag = Tag(name=payload.name, slug=slug)
    session.add(tag)
    session.commit()
    session.refresh(tag)
    return TagRead(id=tag.id, name=tag.name, slug=tag.slug, model_count=0)


@router.delete(
    "/tags/{tag_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    dependencies=[Depends(require_auth)],
    summary="Delete a tag",
)
def delete_tag(
    tag_id: int,
    _: None = Depends(require_auth),
    session: Session = Depends(get_session),
) -> Response:
    tag = get_or_404(session, Tag, tag_id, "tag_not_found")
    session.exec(delete(ModelTagLink).where(ModelTagLink.tag_id == tag_id))  # type: ignore[call-overload]
    session.exec(delete(CollectionTagLink).where(CollectionTagLink.tag_id == tag_id))
    session.exec(delete(FileTagLink).where(FileTagLink.tag_id == tag_id))
    session.exec(
        delete(MultipartModelTagLink).where(MultipartModelTagLink.tag_id == tag_id)
    )
    tag.deleted_at = utcnow()
    session.add(tag)
    content_changed(session, "tag", [tag_id])
    session.commit()
    return Response(status_code=204)


@router.get(
    "/collections/{collection_id}/permissions",
    response_model=List[CollectionPermissionRead],
    summary="List direct permissions for a collection",
)
def list_collection_permissions(
    collection_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> List[CollectionPermissionRead]:
    collection = get_or_404(session, Collection, collection_id, "collection_not_found")
    rbac.require_collection_role(
        session, current_user, collection.id, CollectionRole.ADMIN
    )
    rows = session.exec(
        select(CollectionPermission, User)
        .join(User, User.id == CollectionPermission.user_id)
        .where(CollectionPermission.collection_id == collection_id)
        .order_by(User.username)
    ).all()
    return [
        CollectionPermissionRead(
            user_id=user.id,  # type: ignore[arg-type]
            username=user.username,
            collection_id=permission.collection_id,
            role=permission.role,
            inherited=False,
            include_descendants=permission.include_descendants,
        )
        for permission, user in rows
    ]


@router.put(
    "/collections/{collection_id}/permissions/{user_id}",
    response_model=CollectionPermissionRead,
    summary="Grant or update a collection permission",
)
def upsert_collection_permission(
    collection_id: int,
    user_id: int,
    payload: CollectionPermissionUpdate,
    current_user: User = Depends(require_user),
    _: None = Depends(require_auth),
    session: Session = Depends(get_session),
) -> CollectionPermissionRead:
    collection = get_or_404(session, Collection, collection_id, "collection_not_found")
    rbac.require_collection_role(
        session, current_user, collection.id, CollectionRole.ADMIN
    )
    target_user = get_or_404(session, User, user_id, "user_not_found")
    permission = session.exec(
        select(CollectionPermission).where(
            CollectionPermission.collection_id == collection_id,
            CollectionPermission.user_id == user_id,
        )
    ).first()
    if permission is None:
        permission = CollectionPermission(
            collection_id=collection_id,
            user_id=user_id,
            role=payload.role,
            include_descendants=payload.include_descendants,
        )
    else:
        permission.role = payload.role
        if "include_descendants" in payload.model_fields_set:
            permission.include_descendants = payload.include_descendants
        permission.updated_at = utcnow()
    session.add(permission)
    session.commit()
    return CollectionPermissionRead(
        user_id=target_user.id,  # type: ignore[arg-type]
        username=target_user.username,
        collection_id=collection_id,
        role=permission.role,
        inherited=False,
        include_descendants=permission.include_descendants,
    )


@router.put(
    "/collections/permissions/all/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Grant a role on all live collection trees",
)
def grant_all_collection_permissions(
    user_id: int,
    payload: CollectionPermissionBulkGrant,
    _: User = Depends(require_superuser),
    _auth: None = Depends(require_auth),
    session: Session = Depends(get_session),
) -> Response:
    target = get_or_404(session, User, user_id, "user_not_found")
    if target.deleted_at is not None:
        raise HTTPException(status_code=404, detail="user_not_found")
    rbac.grant_all_collection_trees(session, user_id, payload.role)
    return Response(status_code=204)


@router.delete(
    "/collections/{collection_id}/permissions/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Remove a direct collection permission",
)
def delete_collection_permission(
    collection_id: int,
    user_id: int,
    current_user: User = Depends(require_user),
    _: None = Depends(require_auth),
    session: Session = Depends(get_session),
) -> Response:
    collection = get_or_404(session, Collection, collection_id, "collection_not_found")
    rbac.require_collection_role(
        session, current_user, collection.id, CollectionRole.ADMIN
    )
    permission = session.exec(
        select(CollectionPermission).where(
            CollectionPermission.collection_id == collection_id,
            CollectionPermission.user_id == user_id,
        )
    ).first()
    if permission is None:
        raise HTTPException(status_code=404, detail="permission_not_found")
    session.delete(permission)
    session.commit()
    return Response(status_code=204)
