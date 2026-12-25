"""What a client reads about Pending Imports.

Owns the read projections: one item, the lists, the thumbnail and the recovery
and status views of a browser capture. Nothing here changes an item.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from typing import Literal, NamedTuple, cast

from pydantic import TypeAdapter, ValidationError
from sqlmodel import Session, col, func, or_, select
from sqlmodel.sql.expression import SelectOfScalar

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.logging import get_logger
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    CaptureUploadSlot,
    CaptureUploadSlotState,
    Collection,
    InboxItem,
    InboxItemResult,
    InboxItemResultState,
    InboxItemState,
    InboxSourceKind,
    ModelSourceCover,
    StagingLease,
    User,
)
from app.modules.ingestion.inbox import access, capture_sources, stored_data
from app.modules.storage.storage_backend.runtime import get_backend
from app.schemas.inbox import (
    CaptureRecoveryRead,
    CaptureSourceStatusRead,
    CaptureUploadSlotRead,
    InboxAttentionRead,
    InboxItemRead,
    InboxItemResultRead,
    InboxManifestRead,
)

logger = get_logger(__name__)


_inbox_manifest_adapter = TypeAdapter(InboxManifestRead)


class ImportedCounts(NamedTuple):
    """What a Pending Import has added so far. An archive is one chosen file."""

    files: int
    models: int


def imported_counts(
    session: Session, item_ids: Sequence[int]
) -> dict[int, ImportedCounts]:
    """Count from the recorded results, so a running import reports its progress."""
    counted = session.exec(
        select(
            InboxItemResult.inbox_item_id,
            func.count(col(InboxItemResult.source_selection_id).distinct()),
            func.count(col(InboxItemResult.model_id).distinct()),
        )
        .where(
            col(InboxItemResult.inbox_item_id).in_(item_ids),
            InboxItemResult.state != InboxItemResultState.FAILED,
        )
        .group_by(col(InboxItemResult.inbox_item_id))
    ).all()
    counts = dict.fromkeys(item_ids, ImportedCounts(files=0, models=0))
    counts.update(
        {item_id: ImportedCounts(files, models) for item_id, files, models in counted}
    )
    return counts


def read(
    row: InboxItem,
    session: Session | None = None,
    results: Sequence[InboxItemResult] | None = None,
) -> InboxItemRead:
    """One item as the Pending Imports client reads it.

    Damaged stored data stays untouched for recovery. The read marks the row and
    returns a shape the client can safely render, so one damaged row never hides the
    rest of the list.
    """
    assert row.id is not None
    if results is None and session is not None and row.id is not None:
        results = session.exec(
            select(InboxItemResult)
            .where(InboxItemResult.inbox_item_id == row.id)
            .order_by(col(InboxItemResult.id))
        ).all()
    result_reads = [InboxItemResultRead.model_validate(item) for item in results or []]
    empty_manifest = {
        "kind": "model_files",
        "files": [],
        "selected_ids": [],
        "schema_version": 1,
    }
    data_unreadable = False
    try:
        manifest_dict = stored_data.stored_manifest(row.manifest_json)
    except OperationError:
        data_unreadable = True
        manifest_dict = empty_manifest
    if not manifest_dict.get("kind"):
        manifest_dict = empty_manifest
    try:
        manifest = _inbox_manifest_adapter.validate_python(manifest_dict)
    except ValidationError:
        data_unreadable = True
        manifest = _inbox_manifest_adapter.validate_python(empty_manifest)
    try:
        tags = stored_data.requested_tags(row.requested_tags_json)
    except OperationError:
        data_unreadable = True
        tags = []
    if data_unreadable:
        logger.error("pending import %s has unreadable stored data", row.id)
    return InboxItemRead(
        id=row.id,
        owner_user_id=row.owner_user_id,
        source_kind=row.source_kind,
        source_url=row.source_url,
        display_title=row.display_title,
        source_hostname=row.source_hostname,
        state=row.state,
        on_ready=row.on_ready,
        grouping=row.grouping,
        review_reason=row.review_reason,
        manifest=manifest,
        target_collection_id=row.target_collection_id,
        requested_tags=tags,
        data_unreadable=data_unreadable,
        job_id=row.job_id,
        resulting_model_id=row.resulting_model_id,
        resulting_multipart_model_id=row.resulting_multipart_model_id,
        results=result_reads,
        error_code=row.error_code,
        retryable=row.retryable,
        attempt_count=row.attempt_count,
        created_at=row.created_at,
        updated_at=row.updated_at,
        completed_at=row.completed_at,
        completion=row.completion,
    )


def _cover_slots():
    return select(CaptureUploadSlot).where(
        CaptureUploadSlot.role == "cover",
        CaptureUploadSlot.state == CaptureUploadSlotState.UPLOADED,
        col(CaptureUploadSlot.storage_key).is_not(None),
        or_(
            col(CaptureUploadSlot.image_position).is_(None),
            CaptureUploadSlot.image_position == 0,
        ),
    )


def capture_thumbnail(session: Session, row: InboxItem) -> tuple[bytes, str] | None:
    cover = session.exec(
        _cover_slots().where(CaptureUploadSlot.inbox_item_id == row.id)
    ).first()
    if not cover or not cover.storage_key or row.state == InboxItemState.DISMISSED:
        return None
    try:
        return get_backend().read_bytes(cover.storage_key), cover.media_type
    except FileNotFoundError:
        return None


def list_attention(session: Session, user: User) -> list[InboxAttentionRead]:
    """The six most recent items that wait for the user's decision.

    The attention states are resolved through their index before ordering by age;
    otherwise SQLite can walk later terminal rows seeking six decisions. The owner
    check stays in each state lane as a boolean predicate: an owner-index plan can
    scan every completed capture of an unusually active account when the average owner
    history is small.
    """
    projection = select(
        col(InboxItem.id),
        InboxItem.display_title,
        InboxItem.state,
        InboxItem.updated_at,
    )
    if not user.is_superuser:
        owned = col(InboxItem.owner_user_id) == user.id
        projection = projection.where(owned.is_(True))
    attention = (
        projection.where(col(InboxItem.state) == InboxItemState.REVIEW)
        .union(projection.where(col(InboxItem.state) == InboxItemState.FAILED))
        .subquery()
    )
    rows = session.execute(
        select(
            attention.c.id,
            attention.c.display_title,
            attention.c.state,
            attention.c.updated_at,
        )
        .order_by(attention.c.updated_at.desc(), attention.c.id.desc())
        .limit(6)
    )
    return [
        InboxAttentionRead.model_validate(
            {
                "id": item_id,
                "display_title": title,
                "state": state,
                "updated_at": updated_at,
            }
        )
        for item_id, title, state, updated_at in rows
    ]


def _apply_visibility[T](
    stmt: SelectOfScalar[T], user: User, *, include_completed: bool
) -> SelectOfScalar[T]:
    stmt = stmt.where(InboxItem.state != InboxItemState.DISMISSED)
    if not user.is_superuser:
        stmt = stmt.where(InboxItem.owner_user_id == user.id)
    if not include_completed:
        stmt = stmt.where(InboxItem.state != InboxItemState.COMPLETED)
    return stmt


def count_pending(session: Session, user: User) -> int:
    stmt = select(func.count()).select_from(InboxItem)
    return session.exec(_apply_visibility(stmt, user, include_completed=False)).one()


def list_visible(
    session: Session, user: User, *, include_completed: bool = True
) -> list[InboxItemRead]:
    stmt = _apply_visibility(
        select(InboxItem), user, include_completed=include_completed
    )
    rows = session.exec(
        stmt.order_by(col(InboxItem.updated_at).desc(), col(InboxItem.id).desc())
    ).all()
    if not rows:
        return []
    visible_ids = stmt.with_only_columns(col(InboxItem.id))
    results_stmt = select(InboxItemResult).where(
        col(InboxItemResult.inbox_item_id).in_(visible_ids)
    )
    by_item: dict[int, list[InboxItemResult]] = {}
    has_provenance = False
    for result in session.exec(results_stmt.order_by(col(InboxItemResult.id))):
        by_item.setdefault(result.inbox_item_id, []).append(result)
        has_provenance |= result.provenance_source_id is not None
    saved_covers = (
        set(
            session.exec(
                select(col(ModelSourceCover.provenance_source_id)).where(
                    col(ModelSourceCover.provenance_source_id).in_(
                        results_stmt.with_only_columns(
                            col(InboxItemResult.provenance_source_id)
                        )
                    ),
                    ModelSourceCover.position == 0,
                )
            ).all()
        )
        if has_provenance
        else set()
    )
    cover_ids = set(
        session.execute(
            _cover_slots()
            .with_only_columns(col(CaptureUploadSlot.inbox_item_id))
            .where(col(CaptureUploadSlot.inbox_item_id).in_(visible_ids))
        ).scalars()
    )
    output = []
    for row in rows:
        assert row.id is not None
        results = by_item.get(row.id, [])
        response = read(row, results=results)
        if row.id in cover_ids:
            response.thumbnail_url = f"/api/v1/inbox/{row.id}/thumbnail"
        else:
            for result in results:
                if (
                    result.model_id is not None
                    and result.provenance_source_id in saved_covers
                ):
                    response.thumbnail_url = (
                        f"/api/v1/models/{result.model_id}/provenance/"
                        f"{result.provenance_source_id}/cover/content"
                    )
                    break
        output.append(response)
    return output


def slot_read(slot: CaptureUploadSlot) -> CaptureUploadSlotRead:
    return CaptureUploadSlotRead(
        id=slot.id,
        role=cast(Literal["file", "cover"], slot.role),
        image_position=slot.image_position,
        source_file_id=slot.source_file_id,
        filename=slot.filename,
        media_type=slot.media_type,
        size_bytes=slot.size_bytes,
        sha256=slot.sha256,
        state=slot.state.value,
    )


def capture_recovery(session: Session, user: User, item_id: int) -> CaptureRecoveryRead:
    """What a paired importer needs to resume its own capture.

    Importers recover only their own captures, administrators included. The projection
    never discloses library IDs: the signed-in review page resolves results using its
    normal library authority.
    """
    row = access.require_visible(session, user, item_id)
    if row.owner_user_id != user.id or row.source_kind != InboxSourceKind.BROWSER:
        raise OperationError("pending_import_not_found", kind=ErrorKind.NOT_FOUND)
    slots = list(
        session.exec(
            select(CaptureUploadSlot).where(CaptureUploadSlot.inbox_item_id == row.id)
        ).all()
    )
    leases = session.exec(
        select(StagingLease)
        .join(
            CaptureUploadSlot,
            col(StagingLease.capture_upload_slot_id) == col(CaptureUploadSlot.id),
        )
        .where(CaptureUploadSlot.inbox_item_id == row.id)
    ).all()
    expiry = min(
        (ensure_utc(lease.expires_at) for lease in leases),
        default=ensure_utc(row.created_at)
        + timedelta(days=settings.staging_review_lease_days),
    )
    recoverable = (
        row.state == InboxItemState.CAPTURED
        and len(leases) == len(slots)
        and expiry > utcnow()
    )
    item = read(row, results=[]).model_copy(
        update={"resulting_model_id": None, "resulting_multipart_model_id": None}
    )
    return CaptureRecoveryRead(
        item=item,
        slots=[slot_read(slot) for slot in slots],
        expires_at=expiry,
        recoverable=recoverable,
    )


def capture_source_status(
    session: Session, user: User, source_url: str, *, limit: int = 20
) -> list[CaptureSourceStatusRead]:
    canonical = capture_sources.sanitize_source_url(source_url)
    identity = capture_sources.publication_key(canonical)
    matches = InboxItem.source_url == canonical
    if identity is not None:
        matches = or_(InboxItem.source_identity_key == identity, matches)
    rows = session.exec(
        select(InboxItem, Collection.name)
        .join(
            Collection,
            col(InboxItem.target_collection_id) == col(Collection.id),
            isouter=True,
        )
        .where(
            InboxItem.owner_user_id == user.id,
            matches,
            InboxItem.state != InboxItemState.DISMISSED,
        )
        .order_by(col(InboxItem.updated_at).desc(), col(InboxItem.id).desc())
        .limit(limit)
    ).all()
    added = imported_counts(
        session, [row.id for row, _collection in rows if row.id is not None]
    )
    return [
        CaptureSourceStatusRead(
            id=row.id,
            state=row.state,
            completion=row.completion,
            updated_at=row.updated_at,
            resulting_model_id=row.resulting_model_id,
            resulting_multipart_model_id=row.resulting_multipart_model_id,
            collection_name=collection_name,
            imported_models=added[row.id].models,
        )
        for row, collection_name in rows
        if row.id is not None
    ]
