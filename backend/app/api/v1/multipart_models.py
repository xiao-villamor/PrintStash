"""Standalone multipart model compositions.

These endpoints reference existing Models; they never turn a member into a
hidden child or copy its files/revisions.
"""

from __future__ import annotations

from typing import Optional

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from fastapi import File as UploadFileParam
from printstash_core.files import bounded_slug, slugify
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, delete, select

from app.api.command_actor import CommandActor, command_session, require_command_writer
from app.api.command_execution import bounded_command
from app.api.edit_preconditions import edit_precondition
from app.core.config import settings
from app.core.security import (
    ApiKeyOperation,
    allow_mcp_library_read,
    allow_scoped_api_key,
    require_auth,
    require_user,
)
from app.core.time import utcnow
from app.db.models import (
    Collection,
    CollectionRole,
    Document,
    DocumentKind,
    MultipartModel,
    MultipartModelStar,
    MultipartModelTagLink,
    User,
)
from app.db.projections import content_changed
from app.db.scopes import live
from app.db.session import get_session
from app.db.stored_ids import stored_id
from app.db.text_bounds import column_length
from app.modules.identity import rbac
from app.modules.library import multipart_covers, multipart_models, taxonomy, trash
from app.modules.library.edit_preconditions import (
    EditKind,
    etag,
    expected_base,
)
from app.modules.library.edit_preconditions import claim as claim_edit
from app.modules.library.model_views.trash import list_trashed_multipart
from app.modules.library.multipart_covers import (
    prepare_delete as _prepare_uploaded_cover_delete,
)
from app.modules.library.multipart_covers import uploaded_key as _uploaded_cover_key
from app.modules.media.source_cover_processing import (
    MAX_SOURCE_COVER_BYTES,
    SourceCoverProcessingError,
    process_source_cover_upload,
)
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_deletion import (
    cleanup_status,
    enqueue_prepared_owned_deletion,
    finish_scoped_storage_deletions,
    process_storage_delete_intents,
)
from app.modules.storage.storage_ownership import (
    UnsafeStorageDeleteError,
)
from app.schemas.editing import EditPrecondition
from app.schemas.models import TagSetUpdate
from app.schemas.multipart_models import (
    MultipartMemberRead,
    MultipartModelCreate,
    MultipartModelListItem,
    MultipartModelRead,
    MultipartModelSave,
    MultipartModelStarRead,
    MultipartModelUpdate,
    MultipartPartsReplace,
    MultipartTrashPurgeRead,
    TrashedMultipartModelRead,
)

router = APIRouter(prefix="/multipart-models", tags=["multipart-models"])


def _collection_for_write(
    session: Session, user: User, collection_id: int | None
) -> None:
    if collection_id is not None:
        collection = session.exec(
            select(Collection).where(Collection.id == collection_id, live(Collection))
        ).first()
        if collection is None:
            raise HTTPException(status_code=404, detail="collection_not_found")
    rbac.require_collection_role(session, user, collection_id, CollectionRole.EDIT)


def _unique_slug(session: Session, name: str, *, exclude_id: int | None = None) -> str:
    slug = bounded_slug(slugify(name), column_length(MultipartModel.slug))
    existing = session.exec(
        select(MultipartModel).where(MultipartModel.slug == slug)
    ).first()
    if existing is not None and existing.id != exclude_id:
        raise HTTPException(status_code=409, detail="multipart_model_slug_exists")
    return slug


@router.get(
    "/trash",
    response_model=list[TrashedMultipartModelRead],
    dependencies=[Depends(require_auth)],
    summary="List multipart sets in Trash",
)
def list_multipart_trash(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[TrashedMultipartModelRead]:
    return list_trashed_multipart(
        session,
        current_user,
        limit=limit,
        offset=offset,
        retention_days=int(settings.trash_retention_days),
    )


@router.post(
    "/{multipart_model_id}/restore",
    response_model=MultipartModelRead,
    dependencies=[Depends(require_auth)],
    summary="Restore a multipart set from Trash",
)
def restore_multipart_model(
    multipart_model_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> MultipartModelRead:
    aggregate = rbac.require_multipart_model(
        session,
        current_user,
        multipart_model_id,
        CollectionRole.EDIT,
        include_trashed=True,
    )
    try:
        trash.restore_resource(session, aggregate)
    except trash.PurgeConflictError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="storage_cleanup_blocked") from exc
    return multipart_models.read(session, current_user, aggregate)


@router.delete(
    "/{multipart_model_id}/purge",
    response_model=MultipartTrashPurgeRead,
    dependencies=[Depends(require_auth)],
    summary="Permanently delete a multipart set from Trash",
)
def purge_multipart_model(
    multipart_model_id: int,
    confirm_storage_risk: bool = Query(False),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> MultipartTrashPurgeRead:
    aggregate = rbac.require_multipart_model(
        session,
        current_user,
        multipart_model_id,
        CollectionRole.EDIT,
        include_trashed=True,
    )
    if aggregate.deleted_at is None:
        raise HTTPException(status_code=400, detail="multipart_model_not_in_trash")
    try:
        intent_ids = trash.hard_delete_multipart(
            session, aggregate, confirm_storage_risk=confirm_storage_risk
        )
        session.commit()
    except trash.StorageRiskConfirmationRequired as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    except UnsafeStorageDeleteError as exc:
        session.rollback()
        raise HTTPException(
            status_code=409, detail="storage_ownership_unverified"
        ) from exc
    result = finish_scoped_storage_deletions(intent_ids)
    return MultipartTrashPurgeRead(
        purged_model_ids=[],
        purged_multipart_model_ids=[multipart_model_id],
        purged_count=1,
        storage_completed=result.completed,
        storage_pending=result.pending,
        storage_blocked=result.blocked,
        storage_cleanup_status=cleanup_status(result),
    )


@router.get(
    "", response_model=list[MultipartModelListItem], summary="List multipart models"
)
@allow_mcp_library_read
def list_multipart_models(
    collection: Optional[str] = Query(None),
    direct: bool = Query(False),
    q: Optional[str] = Query(None, max_length=128),
    tag: Optional[list[str]] = Query(None),
    favorites: bool = Query(False, description="Only sets starred by current user"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[MultipartModelListItem]:
    return multipart_models.list_visible(
        session,
        current_user,
        collection=collection,
        direct=direct,
        query=q,
        tag_slugs=tag or [],
        favorites=favorites,
        limit=limit,
        offset=offset,
    )


@router.post(
    "",
    response_model=MultipartModelRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_auth)],
    summary="Create a multipart model",
)
@allow_scoped_api_key(ApiKeyOperation.EDIT)
def create_multipart_model(
    payload: MultipartModelCreate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> MultipartModelRead:
    _collection_for_write(session, current_user, payload.collection_id)
    name = " ".join(payload.name.split())
    if not name:
        raise HTTPException(status_code=422, detail="name_required")
    aggregate = MultipartModel(
        name=name,
        slug=_unique_slug(session, name),
        description=payload.description,
        collection_id=payload.collection_id,
        created_by=current_user.id,
        updated_by=current_user.id,
    )
    session.add(aggregate)
    try:
        if payload.parts:
            session.flush()
            multipart_models.save_in_transaction(
                session, current_user, aggregate, payload.parts
            )
        else:
            content_changed(
                session, "multipart_model", (row.id for row in (aggregate,))
            )
        if payload.guide is not None:
            session.flush()
            guide = Document(
                name=payload.guide.name,
                kind=DocumentKind.MARKDOWN,
                collection_id=aggregate.collection_id,
                multipart_model_id=aggregate.id,
                body=payload.guide.body,
                created_by=current_user.id,
                updated_by=current_user.id,
            )
            session.add(guide)
            content_changed(session, "document", (row.id for row in (guide,)))
        session.commit()
    except multipart_models.MultipartModelError as exc:
        session.rollback()
        code = exc.code
        raise HTTPException(
            status_code=403 if code == "collection_permission_denied" else 400,
            detail=code,
        ) from exc
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(
            status_code=409, detail="multipart_model_slug_exists"
        ) from exc
    session.refresh(aggregate)
    return multipart_models.read(session, current_user, aggregate)


@router.put(
    "/{multipart_model_id}/tags",
    response_model=MultipartModelRead,
    dependencies=[Depends(require_auth)],
    summary="Replace a multipart model's direct tags",
)
def replace_multipart_model_tags(
    multipart_model_id: int,
    response: Response,
    payload: TagSetUpdate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> MultipartModelRead:
    aggregate = rbac.require_multipart_model(
        session, current_user, multipart_model_id, CollectionRole.EDIT
    )
    claim_edit(session, current_user, aggregate, precondition)
    session.exec(
        delete(MultipartModelTagLink).where(
            col(MultipartModelTagLink.multipart_model_id) == multipart_model_id
        )
    )
    tags = taxonomy.resolve_or_create_tags_in_transaction(session, payload.tags)
    for tag in tags:
        session.add(
            MultipartModelTagLink(
                multipart_model_id=multipart_model_id,
                tag_id=stored_id(tag),
            )
        )
    aggregate.updated_at = utcnow()
    aggregate.updated_by = current_user.id
    session.add(aggregate)
    content_changed(session, "multipart_model", [aggregate.id])
    session.commit()
    session.refresh(aggregate)
    result = multipart_models.read(session, current_user, aggregate)
    response.headers["ETag"] = etag(
        EditKind.MULTIPART, result.id, result.edit_version, result.edit_epoch
    )
    return result


@router.get(
    "/{multipart_model_id}",
    response_model=MultipartModelRead,
    summary="Get a multipart model",
)
@allow_mcp_library_read
def get_multipart_model(
    multipart_model_id: int,
    response: Response,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> MultipartModelRead:
    aggregate = rbac.require_multipart_model(
        session, current_user, multipart_model_id, CollectionRole.VIEW
    )
    result = multipart_models.read(session, current_user, aggregate)
    response.headers["ETag"] = etag(
        EditKind.MULTIPART, result.id, result.edit_version, result.edit_epoch
    )
    return result


@router.get(
    "/{multipart_model_id}/cover/content",
    summary="Serve a multipart model's uploaded cover",
)
def get_multipart_model_cover(
    multipart_model_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> Response:
    aggregate = rbac.require_multipart_model(
        session, current_user, multipart_model_id, CollectionRole.VIEW
    )
    key = _uploaded_cover_key(aggregate)
    if key is None:
        raise HTTPException(status_code=404, detail="multipart_cover_not_found")
    backend = get_backend()
    if not backend.exists(key):
        raise HTTPException(status_code=410, detail="multipart_cover_blob_missing")
    return Response(
        content=backend.read_bytes(key),
        media_type=aggregate.cover_content_type or "image/webp",
        headers={
            "Cache-Control": "private, no-cache",
            "ETag": f'"multipart-cover-{aggregate.id}-{aggregate.cover_filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.put(
    "/{multipart_model_id}/cover",
    response_model=MultipartModelRead,
    summary="Upload a multipart model cover",
)
@bounded_command
def put_multipart_model_cover(
    multipart_model_id: int,
    response: Response,
    file: UploadFile = UploadFileParam(...),
    actor: CommandActor = Depends(require_command_writer),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> MultipartModelRead:
    with command_session(actor) as (session, current_user):
        aggregate = rbac.require_multipart_model(
            session, current_user, multipart_model_id, CollectionRole.EDIT
        )
        expected_base(EditKind.MULTIPART, multipart_model_id, precondition)
        data = file.file.read(MAX_SOURCE_COVER_BYTES + 1)
        try:
            processed = process_source_cover_upload(data, file.content_type)
        except SourceCoverProcessingError as exc:
            raise HTTPException(
                status_code=422, detail="multipart_cover_invalid"
            ) from exc

        multipart_covers.publish(
            session, current_user, aggregate, processed, precondition
        )
        response.headers["ETag"] = etag(
            EditKind.MULTIPART,
            stored_id(aggregate),
            aggregate.edit_version,
            aggregate.edit_epoch,
        )
        return multipart_models.read(session, current_user, aggregate)


@router.delete(
    "/{multipart_model_id}/cover",
    response_model=MultipartModelRead,
    dependencies=[Depends(require_auth)],
    summary="Remove a multipart model's uploaded cover",
)
def delete_multipart_model_cover(
    multipart_model_id: int,
    response: Response,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> MultipartModelRead:
    aggregate = rbac.require_multipart_model(
        session, current_user, multipart_model_id, CollectionRole.EDIT
    )
    claim_edit(session, current_user, aggregate, precondition)
    retirement = _prepare_uploaded_cover_delete(session, aggregate)
    if retirement is None:
        raise HTTPException(status_code=404, detail="multipart_cover_not_found")
    aggregate.updated_by = current_user.id
    aggregate.updated_at = utcnow()
    session.add(aggregate)
    content_changed(session, "multipart_model", [aggregate.id])
    session.flush()
    enqueue_prepared_owned_deletion(session, retirement, required_proof=True)
    session.commit()
    process_storage_delete_intents()
    session.refresh(aggregate)
    response.headers["ETag"] = etag(
        EditKind.MULTIPART,
        stored_id(aggregate),
        aggregate.edit_version,
        aggregate.edit_epoch,
    )
    return multipart_models.read(session, current_user, aggregate)


@router.patch(
    "/{multipart_model_id}",
    response_model=MultipartModelRead,
    dependencies=[Depends(require_auth)],
    summary="Update multipart model metadata or move it to another collection",
)
def update_multipart_model(
    multipart_model_id: int,
    response: Response,
    payload: MultipartModelUpdate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> MultipartModelRead:
    aggregate = rbac.require_multipart_model(
        session, current_user, multipart_model_id, CollectionRole.EDIT
    )
    claim_edit(session, current_user, aggregate, precondition)
    if payload.name is not None:
        name = " ".join(payload.name.split())
        if not name:
            raise HTTPException(status_code=422, detail="name_required")
        if name != aggregate.name:
            aggregate.slug = _unique_slug(
                session, name, exclude_id=stored_id(aggregate)
            )
            aggregate.name = name
    if "description" in payload.model_fields_set:
        aggregate.description = payload.description
    if "collection_id" in payload.model_fields_set:
        _collection_for_write(session, current_user, payload.collection_id)
        aggregate.collection_id = payload.collection_id
    removed_uploaded_cover = None
    if "cover_image_url" in payload.model_fields_set:
        if payload.cover_image_url is not None and aggregate.cover_filename is not None:
            removed_uploaded_cover = _prepare_uploaded_cover_delete(session, aggregate)
        aggregate.cover_image_url = (
            str(payload.cover_image_url)
            if payload.cover_image_url is not None
            else None
        )
    aggregate.updated_by = current_user.id
    aggregate.updated_at = utcnow()
    session.add(aggregate)
    try:
        content_changed(session, "multipart_model", (row.id for row in (aggregate,)))
        session.flush()
        if removed_uploaded_cover is not None:
            enqueue_prepared_owned_deletion(
                session, removed_uploaded_cover, required_proof=True
            )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(
            status_code=409, detail="multipart_model_slug_exists"
        ) from exc
    session.refresh(aggregate)
    result = multipart_models.read(session, current_user, aggregate)
    if removed_uploaded_cover:
        process_storage_delete_intents()
    response.headers["ETag"] = etag(
        EditKind.MULTIPART, result.id, result.edit_version, result.edit_epoch
    )
    return result


@router.put(
    "/{multipart_model_id}/parts",
    response_model=MultipartModelRead,
    dependencies=[Depends(require_auth)],
    summary="Replace multipart model composition",
)
def replace_multipart_parts(
    multipart_model_id: int,
    response: Response,
    payload: MultipartPartsReplace,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> MultipartModelRead:
    aggregate = rbac.require_multipart_model(
        session, current_user, multipart_model_id, CollectionRole.EDIT
    )
    claim_edit(session, current_user, aggregate, precondition)
    try:
        result = multipart_models.replace_parts(
            session, current_user, aggregate, payload.parts
        )
        response.headers["ETag"] = etag(
            EditKind.MULTIPART, result.id, result.edit_version, result.edit_epoch
        )
        return result
    except multipart_models.MultipartModelError as exc:
        session.rollback()
        code = exc.code
        if code == "collection_permission_denied":
            raise HTTPException(status_code=403, detail=code) from exc
        raise HTTPException(status_code=400, detail=code) from exc
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail="multipart_parts_invalid") from exc


@router.put(
    "/{multipart_model_id}",
    response_model=MultipartModelRead,
    dependencies=[Depends(require_auth)],
    summary="Atomically update metadata and multipart composition",
)
def save_multipart_model(
    multipart_model_id: int,
    response: Response,
    payload: MultipartModelSave,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> MultipartModelRead:
    aggregate = rbac.require_multipart_model(
        session, current_user, multipart_model_id, CollectionRole.EDIT
    )
    claim_edit(session, current_user, aggregate, precondition)
    name: str | None = None
    slug: str | None = None
    if payload.name is not None:
        name = " ".join(payload.name.split())
        if not name:
            raise HTTPException(status_code=422, detail="name_required")
        if name != aggregate.name:
            slug = _unique_slug(session, name, exclude_id=stored_id(aggregate))
    collection_set = "collection_id" in payload.model_fields_set
    if collection_set:
        _collection_for_write(session, current_user, payload.collection_id)
    removed_uploaded_cover = None
    if payload.cover_image_url is not None and aggregate.cover_filename is not None:
        removed_uploaded_cover = _prepare_uploaded_cover_delete(session, aggregate)
    try:
        result = multipart_models.save(
            session,
            current_user,
            aggregate,
            payload.parts,
            name=name,
            slug=slug,
            description=payload.description,
            description_set="description" in payload.model_fields_set,
            collection_id=payload.collection_id,
            collection_set=collection_set,
            cover_model_id=payload.cover_model_id,
            cover_model_set="cover_model_id" in payload.model_fields_set,
            cover_image_url=(
                str(payload.cover_image_url)
                if payload.cover_image_url is not None
                else None
            ),
            cover_image_set="cover_image_url" in payload.model_fields_set,
            cover_retirement=removed_uploaded_cover,
        )
        if removed_uploaded_cover:
            process_storage_delete_intents()
        response.headers["ETag"] = etag(
            EditKind.MULTIPART, result.id, result.edit_version, result.edit_epoch
        )
        return result
    except multipart_models.MultipartModelError as exc:
        session.rollback()
        code = exc.code
        if code == "collection_permission_denied":
            raise HTTPException(status_code=403, detail=code) from exc
        raise HTTPException(status_code=400, detail=code) from exc
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail="multipart_parts_invalid") from exc


@router.get(
    "/{multipart_model_id}/candidates",
    response_model=list[MultipartMemberRead],
    summary="List readable Models for multipart parts",
)
def list_multipart_candidates(
    multipart_model_id: int,
    q: Optional[str] = Query(None, max_length=128),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    collection: Optional[str] = Query(None, max_length=1024),
    direct: bool = Query(False),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[MultipartMemberRead]:
    rbac.require_multipart_model(
        session, current_user, multipart_model_id, CollectionRole.VIEW
    )
    return multipart_models.candidates(
        session,
        current_user,
        query=q,
        limit=limit,
        offset=offset,
        collection=collection,
        direct=direct,
    )


@router.put(
    "/{multipart_model_id}/star",
    response_model=MultipartModelStarRead,
    dependencies=[Depends(require_auth)],
    summary="Star a multipart model",
)
def star_multipart_model(
    multipart_model_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> MultipartModelStarRead:
    rbac.require_multipart_model(
        session, current_user, multipart_model_id, CollectionRole.VIEW
    )
    existing = session.exec(
        select(MultipartModelStar).where(
            col(MultipartModelStar.user_id) == current_user.id,
            col(MultipartModelStar.multipart_model_id) == multipart_model_id,
        )
    ).first()
    if existing is None:
        session.add(
            MultipartModelStar(
                user_id=stored_id(current_user), multipart_model_id=multipart_model_id
            )
        )
        session.commit()
    return MultipartModelStarRead(multipart_model_id=multipart_model_id, starred=True)


@router.delete(
    "/{multipart_model_id}/star",
    response_model=MultipartModelStarRead,
    dependencies=[Depends(require_auth)],
    summary="Unstar a multipart model",
)
def unstar_multipart_model(
    multipart_model_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> MultipartModelStarRead:
    rbac.require_multipart_model(
        session, current_user, multipart_model_id, CollectionRole.VIEW
    )
    session.exec(
        delete(MultipartModelStar).where(
            col(MultipartModelStar.user_id) == current_user.id,
            col(MultipartModelStar.multipart_model_id) == multipart_model_id,
        )
    )
    session.commit()
    return MultipartModelStarRead(multipart_model_id=multipart_model_id, starred=False)


@router.delete(
    "/{multipart_model_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    dependencies=[Depends(require_auth)],
    summary="Move a multipart set to Trash",
)
def delete_multipart_model(
    multipart_model_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> Response:
    aggregate = rbac.require_multipart_model(
        session, current_user, multipart_model_id, CollectionRole.EDIT
    )
    trash.soft_delete_multipart(session, aggregate, current_user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
