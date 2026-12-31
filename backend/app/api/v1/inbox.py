from __future__ import annotations

from contextlib import AbstractContextManager, asynccontextmanager
from io import BytesIO
from pathlib import Path
from typing import AsyncIterator, BinaryIO

from anyio import CancelScope, CapacityLimiter, to_thread
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi import (
    Path as PathParam,
)
from fastapi.responses import JSONResponse
from sqlmodel import Session

from app.api.command_actor import (
    CommandActor,
    command_session,
    require_capture_actor,
    require_command_user,
    require_command_writer,
)
from app.api.command_execution import bounded_command, run_command
from app.core.config import settings
from app.core.logging import get_logger
from app.core.security import (
    allow_mcp_upload,
    delegated_mcp_identity,
    require_auth,
    require_user,
)
from app.db.models import (
    CaptureUploadSlotState,
    Collection,
    CollectionRole,
    InboxItem,
    InboxItemState,
    InboxSourceKind,
    JobKind,
    User,
)
from app.db.pending_import_lifecycle import PENDING_IMPORT
from app.db.session import get_session, get_session_factory
from app.modules.ingestion import importer, staging_leases
from app.modules.ingestion.inbox import (
    access,
    capture_sessions,
    capture_slots,
    disposal,
    intake,
    review,
    stored_data,
    views,
)
from app.modules.storage import storage
from app.modules.work import nudge
from app.schemas.inbox import (
    CaptureCapabilitiesRead,
    CaptureDestinationRead,
    CaptureRecoveryRead,
    CaptureSessionCreate,
    CaptureSourceStatusRead,
    CaptureStatusRead,
    CaptureUploadFileDeclaration,
    CaptureUploadPartRead,
    CaptureUploadSlotRead,
    CaptureUploadSlotsCreate,
    CaptureUploadSlotsRead,
    InboxAttentionRead,
    InboxBatchRequest,
    InboxImportRequest,
    InboxItemCreate,
    InboxItemRead,
    InboxItemUpdate,
)

logger = get_logger(__name__)
router = APIRouter(prefix="/inbox", tags=["pending imports"])


@router.post("/capture-sessions", response_model=CaptureRecoveryRead, status_code=201)
@bounded_command
def start_capture_session(
    payload: CaptureSessionCreate, actor: CommandActor = Depends(require_capture_actor)
) -> CaptureRecoveryRead:
    with command_session(actor) as (session, user):
        try:
            row = capture_sessions.start_capture_session(session, user, payload)
        except staging_leases.StagingCapacityExceeded as exc:
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        except (ValueError, importer.ImportError_) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        assert row.id is not None
        return views.capture_recovery(session, user, row.id)


@router.post(
    "/{item_id}/capture-files", response_model=CaptureUploadSlotRead, status_code=201
)
@bounded_command
def declare_capture_file(
    item_id: int,
    payload: CaptureUploadFileDeclaration,
    actor: CommandActor = Depends(require_capture_actor),
) -> CaptureUploadSlotRead:
    with command_session(actor) as (session, user):
        try:
            return views.slot_read(
                capture_sessions.declare_capture_file(session, user, item_id, payload)
            )
        except staging_leases.StagingCapacityExceeded as exc:
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        except (ValueError, importer.ImportError_) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/{item_id}/capture-images/{position}",
    response_model=CaptureUploadSlotRead,
    status_code=201,
)
@bounded_command
def declare_capture_image(
    item_id: int,
    position: int,
    payload: CaptureUploadFileDeclaration,
    actor: CommandActor = Depends(require_capture_actor),
) -> CaptureUploadSlotRead:
    with command_session(actor) as (session, user):
        try:
            return views.slot_read(
                capture_sessions.declare_capture_image(
                    session, user, item_id, position, payload
                )
            )
        except staging_leases.StagingCapacityExceeded as exc:
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        except (ValueError, importer.ImportError_) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/capture-capabilities", response_model=CaptureCapabilitiesRead)
@bounded_command
def capture_capabilities(
    actor: CommandActor = Depends(require_capture_actor),
) -> CaptureCapabilitiesRead:
    with command_session(actor):
        return CaptureCapabilitiesRead(
            owner_user_id=actor.user_id,
            schema_versions=[1, 2, 3],
            resumable_slots=True,
            capture_preferences=True,
            resumable_cover=True,
            resumable_gallery=True,
            upload_parts=True,
            idempotent_requests=True,
            storage="managed",
            max_files=64,
            max_file_bytes=settings.max_upload_bytes,
        )


@router.get("/capture-destinations", response_model=list[CaptureDestinationRead])
@bounded_command
def capture_destinations(
    q: str = Query("", max_length=128),
    limit: int = Query(20, ge=1, le=20),
    actor: CommandActor = Depends(require_capture_actor),
) -> list[CaptureDestinationRead]:
    from app.modules.library import collection_tree

    with command_session(actor) as (session, user):
        page = collection_tree.search(
            session,
            user,
            query=q,
            minimum=CollectionRole.EDIT,
            cursor=None,
            limit=limit,
        )
        return [
            CaptureDestinationRead(id=item.id, label=item.display_path)
            for item in page.items
        ]


@router.get("/capture-source-status", response_model=list[CaptureSourceStatusRead])
@bounded_command
def capture_source_status(
    source_url: str = Query(min_length=1, max_length=2048),
    limit: int = Query(default=20, ge=1, le=20),
    actor: CommandActor = Depends(require_capture_actor),
) -> list[CaptureSourceStatusRead]:
    with command_session(actor) as (session, user):
        try:
            return views.capture_source_status(session, user, source_url, limit=limit)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{item_id}/capture-status", response_model=CaptureStatusRead)
@bounded_command
def capture_status(
    item_id: int, actor: CommandActor = Depends(require_capture_actor)
) -> CaptureStatusRead:
    with command_session(actor) as (session, user):
        row = session.get(InboxItem, item_id)
        if row is None or row.owner_user_id != user.id:
            raise HTTPException(status_code=404, detail="pending_import_not_found")
        collection = (
            session.get(Collection, row.target_collection_id)
            if row.target_collection_id is not None
            else None
        )
        added = views.imported_counts(session, [item_id])[item_id]
        return CaptureStatusRead(
            id=item_id,
            state=row.state,
            review_reason=row.review_reason,
            error_code=row.error_code,
            resulting_model_id=row.resulting_model_id,
            resulting_multipart_model_id=row.resulting_multipart_model_id,
            collection_name=collection.name if collection is not None else None,
            completion=row.completion,
            imported_files=added.files,
            imported_models=added.models,
        )


@router.get("/{item_id}/capture-upload", response_model=CaptureRecoveryRead)
@bounded_command
def recover_capture_upload(
    item_id: int, actor: CommandActor = Depends(require_capture_actor)
) -> CaptureRecoveryRead:
    with command_session(actor) as (session, user):
        return views.capture_recovery(session, user, item_id)


@router.post(
    "",
    response_model=InboxItemRead,
    status_code=status.HTTP_202_ACCEPTED,
)
@allow_mcp_upload
@bounded_command
def capture(
    payload: InboxItemCreate,
    actor: CommandActor = Depends(require_capture_actor),
) -> InboxItemRead:
    with command_session(actor) as (session, current_user):
        try:
            row = intake.create(session, current_user, payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except importer.ImportError_ as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        assert row.id is not None
        if row.state == InboxItemState.CAPTURED:
            nudge(JobKind.INGESTION_INBOX_RESOLVE)
        return views.read(row, session)


def _start_import(session: Session, row, selected_ids: list[str]) -> None:
    if review.begin_import(session, row, selected_ids) is not None:
        nudge(JobKind.INGESTION_INBOX_IMPORT)
    session.refresh(row)


@router.post(
    "/capture-upload-slots",
    response_model=CaptureUploadSlotsRead,
    status_code=status.HTTP_201_CREATED,
)
@bounded_command
def create_capture_upload_slots(
    payload: CaptureUploadSlotsCreate,
    actor: CommandActor = Depends(require_capture_actor),
) -> CaptureUploadSlotsRead:
    with command_session(actor) as (session, current_user):
        try:
            row, slots = capture_sessions.create_capture_upload_slots(
                session, current_user, payload
            )
        except staging_leases.StagingCapacityExceeded as exc:
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        except (ValueError, importer.ImportError_) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return CaptureUploadSlotsRead(
            item=views.read(row, session),
            slots=[views.slot_read(slot) for slot in slots],
        )


@router.put("/capture-upload-slots/{slot_id}", response_model=CaptureUploadSlotRead)
async def put_capture_upload_slot(
    slot_id: str,
    request: Request,
    actor: CommandActor = Depends(require_capture_actor),
) -> CaptureUploadSlotRead:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail="invalid_content_length"
            ) from exc
        if declared_length > settings.max_upload_bytes:
            raise HTTPException(status_code=413, detail="upload_too_large")
    staged_path: Path | None = None
    try:
        staged_path = await run_command(_prepare_capture_upload, actor, slot_id)
        received = 0
        # No SQL Session or thread is retained while waiting for the sender.
        async with _capture_slot_writer(slot_id) as target:
            async for chunk in request.stream():
                received += len(chunk)
                if received > settings.max_upload_bytes:
                    raise HTTPException(status_code=413, detail="upload_too_large")
                await run_command(target.write, chunk)
        uploaded = await run_command(
            _publish_capture_slot,
            actor,
            slot_id,
            media_type=request.headers.get("content-type"),
            staged_path=staged_path,
        )
    except storage.UploadTooLarge as exc:
        raise HTTPException(status_code=413, detail="upload_too_large") from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=409
            if str(exc) == "capture_upload_slot_not_uploadable"
            else 400,
            detail=str(exc),
        ) from exc
    except staging_leases.StagingLeaseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    finally:
        if staged_path is not None:
            with CancelScope(shield=True):
                await to_thread.run_sync(
                    _cleanup_capture_slot_staging, slot_id, limiter=CapacityLimiter(1)
                )
    return uploaded


def _prepare_capture_upload(actor: CommandActor, slot_id: str) -> Path:
    with command_session(actor) as (session, user):
        access.require_capture_slot(session, user, slot_id)
        return staging_leases.prepare_capture_slot_staging(session, slot_id=slot_id)


def _open_capture_spool(
    slot_id: str, start: int = 0
) -> tuple[AbstractContextManager[BinaryIO], BinaryIO]:
    with get_session_factory().scoped_session() as session:
        context = staging_leases.open_capture_slot_staging(
            session, slot_id=slot_id, start=start
        )
        target = context.__enter__()
        # The context retains an open, identity-checked descriptor. Its exit only
        # flushes and validates that descriptor/path; it does not access SQL.
        return context, target


@asynccontextmanager
async def _capture_slot_writer(slot_id: str, start: int = 0) -> AsyncIterator[BinaryIO]:
    exit_limiter = CapacityLimiter(1)
    with CancelScope(shield=True):
        context, target = await run_command(_open_capture_spool, slot_id, start)
    try:
        yield target
    except BaseException as exc:
        with CancelScope(shield=True):
            await to_thread.run_sync(
                context.__exit__,
                type(exc),
                exc,
                exc.__traceback__,
                limiter=exit_limiter,
            )
        raise
    else:
        with CancelScope(shield=True):
            await to_thread.run_sync(
                context.__exit__, None, None, None, limiter=exit_limiter
            )


def _publish_capture_slot(
    actor: CommandActor,
    slot_id: str,
    *,
    media_type: str | None,
    staged_path: Path,
) -> CaptureUploadSlotRead:
    with command_session(actor) as (session, user), BytesIO() as empty_stream:
        slot = access.require_capture_slot(session, user, slot_id)
        uploaded = capture_slots.upload_capture_slot(
            session,
            slot,
            stream=empty_stream,
            media_type=media_type,
            staged_path=staged_path,
        )
        return views.slot_read(uploaded)


@router.put(
    "/capture-upload-slots/{slot_id}/parts/{offset}",
    response_model=CaptureUploadPartRead,
    responses={409: {"description": "The part does not continue the stored bytes."}},
)
async def put_capture_upload_part(
    slot_id: str,
    request: Request,
    offset: int = PathParam(ge=0),
    actor: CommandActor = Depends(require_capture_actor),
) -> CaptureUploadPartRead | JSONResponse:
    """Store one part of a slot's file; ``complete`` publishes the whole.

    Proxies in front of a server often cap one request's body (nginx at 1 MiB
    by default, Cloudflare at 100 MB). Parts keep each request under such a
    cap. The spool stays between parts; a part repeated after a lost response
    replaces the bytes from its offset, and a part past the stored bytes is
    refused with how many bytes the server really holds.
    """
    size_bytes = await run_command(_prepare_capture_part, actor, slot_id, offset)
    received = offset
    try:
        async with _capture_slot_writer(slot_id, offset) as target:
            async for chunk in request.stream():
                received += len(chunk)
                if received > size_bytes:
                    raise HTTPException(
                        status_code=413, detail="capture_upload_part_past_declared_size"
                    )
                await run_command(target.write, chunk)
    except staging_leases.CaptureSpoolOffsetMismatch as exc:
        return JSONResponse(
            status_code=409,
            content={
                "detail": "capture_upload_offset_mismatch",
                "received_bytes": exc.received_bytes,
            },
        )
    except staging_leases.StagingLeaseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return CaptureUploadPartRead(received_bytes=received)


def _prepare_capture_part(actor: CommandActor, slot_id: str, offset: int) -> int:
    with command_session(actor) as (session, user):
        slot = access.require_capture_slot(session, user, slot_id)
        if slot.state != CaptureUploadSlotState.PENDING:
            raise HTTPException(
                status_code=409, detail="capture_upload_slot_not_uploadable"
            )
        if offset > slot.size_bytes:
            raise HTTPException(
                status_code=413, detail="capture_upload_part_past_declared_size"
            )
        if offset == 0:
            # The first part claims a fresh spool, exactly like a whole upload.
            staging_leases.prepare_capture_slot_staging(session, slot_id=slot_id)
        return slot.size_bytes


@router.post(
    "/capture-upload-slots/{slot_id}/complete", response_model=CaptureUploadSlotRead
)
async def complete_capture_upload_slot(
    slot_id: str,
    actor: CommandActor = Depends(require_capture_actor),
) -> CaptureUploadSlotRead:
    """Verify the parts against the declared size and hash, then publish them."""
    try:
        return await run_command(_publish_capture_parts, actor, slot_id)
    except storage.UploadTooLarge as exc:
        raise HTTPException(status_code=413, detail="upload_too_large") from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=409
            if str(exc) == "capture_upload_slot_not_uploadable"
            else 400,
            detail=str(exc),
        ) from exc
    except staging_leases.StagingLeaseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    finally:
        # Published or refused, these parts are finished; a retry starts over.
        with CancelScope(shield=True):
            await to_thread.run_sync(
                _cleanup_capture_slot_staging, slot_id, limiter=CapacityLimiter(1)
            )


def _publish_capture_parts(actor: CommandActor, slot_id: str) -> CaptureUploadSlotRead:
    with command_session(actor) as (session, user), BytesIO() as empty_stream:
        slot = access.require_capture_slot(session, user, slot_id)
        if slot.state == CaptureUploadSlotState.UPLOADED:
            # A repeated completion after a lost response.
            return views.slot_read(slot)
        uploaded = capture_slots.upload_capture_slot(
            session,
            slot,
            stream=empty_stream,
            # Parts carry no file media type; the declaration is the record.
            media_type=slot.media_type,
            staged_path=staging_leases.capture_slot_staging_path(slot_id),
        )
        return views.slot_read(uploaded)


def _cleanup_capture_slot_staging(slot_id: str) -> None:
    with get_session_factory().scoped_session() as session:
        try:
            if staging_leases.remove_capture_slot_staging(session, slot_id=slot_id):
                session.commit()
        except Exception:  # noqa: BLE001 - cleanup must not mask the upload outcome
            session.rollback()
            logger.warning(
                "capture slot staging cleanup failed slot_id=%s", slot_id, exc_info=True
            )


@router.post("/{item_id}/capture-upload-finalize", response_model=InboxItemRead)
@bounded_command
def finalize_capture_upload(
    item_id: int,
    actor: CommandActor = Depends(require_capture_actor),
) -> InboxItemRead:
    with command_session(actor) as (session, current_user):
        return views.read(
            capture_sessions.finalize_capture_upload(session, current_user, item_id),
            session,
        )


@router.delete("/{item_id}/capture-upload", status_code=status.HTTP_204_NO_CONTENT)
@bounded_command
def cancel_capture_upload(
    item_id: int,
    actor: CommandActor = Depends(require_capture_actor),
) -> Response:
    """Release an unfinished capture's exact slot leases after extension failure."""
    with command_session(actor) as (session, current_user):
        row = access.require_visible(session, current_user, item_id)
        if row.owner_user_id != current_user.id:
            raise HTTPException(status_code=404, detail="pending_import_not_found")
        if (
            row.source_kind != InboxSourceKind.BROWSER
            or row.state != InboxItemState.CAPTURED
        ):
            raise HTTPException(status_code=409, detail="capture_not_pending")
        disposal.dismiss(session, row)
        return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/browser-upload",
    response_model=InboxItemRead,
    status_code=status.HTTP_201_CREATED,
)
@bounded_command
def capture_browser_upload(
    file: UploadFile = File(...),
    source_url: str = Form(..., min_length=1, max_length=2048),
    title: str | None = Form(None, max_length=255),
    capture_source: str | None = Form(None, max_length=262144),
    actor: CommandActor = Depends(require_capture_actor),
) -> InboxItemRead:
    """Accept browser-selected model bytes and optional bounded provenance."""
    with command_session(actor) as (session, current_user):
        if not file.filename:
            raise HTTPException(status_code=400, detail="filename_required")
        try:
            row = intake.create_browser_upload(
                session,
                current_user,
                source_url=source_url,
                title=title,
                capture_source=capture_source,
                filename=file.filename,
                stream=file.file,
            )
        except storage.UploadTooLarge as exc:
            raise HTTPException(status_code=413, detail="upload_too_large") from exc
        except staging_leases.StagingCapacityExceeded as exc:
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        except (ValueError, importer.ImportError_) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return views.read(row, session)


@router.get("", response_model=list[InboxItemRead])
def list_items(
    include_completed: bool = Query(True),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[InboxItemRead]:
    return views.list_visible(
        session, current_user, include_completed=include_completed
    )


@router.get("/count")
def count_pending_items(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> int:
    return views.count_pending(session, current_user)


@router.post("/batch", response_model=list[InboxItemRead])
@bounded_command
def batch_items(
    payload: InboxBatchRequest,
    actor: CommandActor = Depends(require_command_writer),
) -> list[InboxItemRead]:
    with command_session(actor) as (session, current_user):
        output: list[InboxItemRead] = []
        for item_id in dict.fromkeys(payload.item_ids):
            row = access.require_visible(session, current_user, item_id)
            assert row.id is not None
            if payload.action == "set_collection":
                row = review.update(
                    session,
                    current_user,
                    row,
                    InboxItemUpdate(collection_id=payload.collection_id),
                )
            elif payload.action == "add_tags":
                tags = list(
                    dict.fromkeys(
                        [
                            *stored_data.requested_tags(row.requested_tags_json),
                            *payload.tags,
                        ]
                    )
                )
                row = review.update(
                    session, current_user, row, InboxItemUpdate(tags=tags)
                )
            elif payload.action == "retry":
                row = review.retry(session, row)
                assert row.id is not None
                if row.state == InboxItemState.CAPTURED:
                    nudge(JobKind.INGESTION_INBOX_RESOLVE)
            elif payload.action == "import":
                if row.state != InboxItemState.REVIEW:
                    continue
                if payload.use_default_destination:
                    review.begin_ready_import(session, row)
                else:
                    _start_import(session, row, [])
            else:
                disposal.dismiss(session, row)
            session.refresh(row)
            output.append(views.read(row, session))
        return output


@router.get("/{item_id}/thumbnail")
@bounded_command
def capture_thumbnail(
    item_id: int, actor: CommandActor = Depends(require_command_user)
) -> Response:
    with command_session(actor) as (session, user):
        row = access.require_visible(session, user, item_id)
        thumbnail = views.capture_thumbnail(session, row)
        if thumbnail is None:
            raise HTTPException(status_code=404, detail="capture_thumbnail_not_found")
        return Response(
            thumbnail[0],
            media_type=thumbnail[1],
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )


@router.get("/attention", response_model=list[InboxAttentionRead])
def list_attention(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[InboxAttentionRead]:
    return views.list_attention(session, current_user)


@router.get("/{item_id}", response_model=InboxItemRead)
@allow_mcp_upload
def get_item(
    item_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> InboxItemRead:
    row = access.require_visible(session, current_user, item_id)
    if (
        delegated_mcp_identity.get() is not None
        and row.owner_user_id != current_user.id
    ):
        raise HTTPException(404, "pending_import_not_found")
    return views.read(row, session)


@router.patch(
    "/{item_id}", response_model=InboxItemRead, dependencies=[Depends(require_auth)]
)
def update_item(
    item_id: int,
    payload: InboxItemUpdate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> InboxItemRead:
    row = access.require_visible(session, current_user, item_id)
    return views.read(review.update(session, current_user, row, payload), session)


@router.post(
    "/{item_id}/resolve",
    response_model=InboxItemRead,
)
@bounded_command
def resolve_item(
    item_id: int,
    actor: CommandActor = Depends(require_command_writer),
) -> InboxItemRead:
    with command_session(actor) as (session, current_user):
        row = access.require_visible(session, current_user, item_id)
        if row.state not in {InboxItemState.CAPTURED, InboxItemState.FAILED}:
            raise HTTPException(status_code=409, detail="pending_import_not_resolvable")
        assert row.id is not None
        if row.state == InboxItemState.FAILED:
            # Re-resolving is intent: the item becomes CAPTURED, which is exactly
            # what the resolve source looks for.
            PENDING_IMPORT.enter(row, InboxItemState.CAPTURED)
            row.error_code = None
            session.add(row)
            session.commit()
            session.refresh(row)
        nudge(JobKind.INGESTION_INBOX_RESOLVE)
        return views.read(row, session)


@router.post(
    "/{item_id}/import",
    response_model=InboxItemRead,
)
@bounded_command
def import_item(
    item_id: int,
    payload: InboxImportRequest,
    actor: CommandActor = Depends(require_command_writer),
) -> InboxItemRead:
    with command_session(actor) as (session, current_user):
        row = access.require_visible(session, current_user, item_id)
        if row.state != InboxItemState.REVIEW:
            raise HTTPException(status_code=409, detail="pending_import_not_ready")
        assert row.id is not None
        _start_import(session, row, payload.selected_ids)
        return views.read(row, session)


@router.post(
    "/{item_id}/retry",
    response_model=InboxItemRead,
)
@bounded_command
def retry_item(
    item_id: int,
    actor: CommandActor = Depends(require_command_writer),
) -> InboxItemRead:
    with command_session(actor) as (session, current_user):
        row = review.retry(
            session, access.require_visible(session, current_user, item_id)
        )
        assert row.id is not None
        if row.state == InboxItemState.CAPTURED:
            nudge(JobKind.INGESTION_INBOX_RESOLVE)
        elif row.state == InboxItemState.REVIEW:
            _start_import(session, row, stored_data.selected_ids(row.manifest_json))
        return views.read(row, session)


@router.delete(
    "/{item_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_auth)],
)
def dismiss_item(
    item_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> Response:
    disposal.dismiss(session, access.require_visible(session, current_user, item_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
