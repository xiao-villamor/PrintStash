from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
import zipfile
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any, BinaryIO, Literal, cast
from urllib.parse import urlsplit

from printstash_core.imports import (
    CaptureContractError,
    CaptureManifest,
    CaptureManifestV2,
    CaptureSource,
    ResolvedAsset,
    StagedAsset,
    canonicalize_provider_url,
    parse_capture_manifest,
)
from printstash_core.imports.contracts import MAX_MANIFEST_BYTES, CaptureFile
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import update as sql_update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlmodel import Session, col, or_, select

from app.core.cancellation import OperationCancelled, checkpoint
from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.logging import get_logger
from app.core.metrics import record_capture_operation
from app.core.provider_redaction import redact_url
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    SUFFIX_TO_FILE_TYPE,
    ArtifactProvenanceLink,
    CaptureUploadSlot,
    CaptureUploadSlotState,
    Collection,
    CollectionRole,
    InboxImportIntent,
    InboxItem,
    InboxItemCompletion,
    InboxItemResult,
    InboxItemResultState,
    InboxItemState,
    InboxReviewReason,
    InboxSourceKind,
    IngestionEntryState,
    IngestionScratchWindow,
    Job,
    JobKind,
    JobState,
    ModelProvenanceSource,
    ModelSourceCover,
    StagingLease,
    StorageDeleteIntent,
    User,
)
from app.db.session import SessionFactory, get_session_factory
from app.modules.identity import rbac
from app.modules.ingestion import (
    import_resolvers,
    importer,
    scratch_windows,
    staging_cleanup,
    staging_leases,
)
from app.modules.ingestion.batch_contracts import (
    ArchiveSource,
    EntryRecord,
    EntrySpec,
    StagedArchiveEntry,
)
from app.modules.ingestion.batch_session import StagedInput
from app.modules.library import source_covers, taxonomy
from app.modules.media.source_cover_processing import process_source_cover_upload
from app.modules.storage import storage
from app.modules.storage.capacity import CapacityManager, CapacityResource
from app.modules.storage.hashing import sha256_file
from app.modules.storage.storage_backend.contracts import (
    CreationReceipt,
    StorageBackend,
    StorageCollisionError,
    StorageTier,
)
from app.modules.storage.storage_backend.runtime import (
    StorageBackendNotBound,
    get_backend,
)
from app.modules.storage.storage_deletion import (
    enqueue_prevalidated_receipt,
    receipt_deletion_tier,
)
from app.modules.storage.storage_ownership import (
    abandon_publication,
    adopt_publication,
    prepare_file,
    provider_ref_for_backend,
)
from app.modules.storage.storage_paths import unlink_managed_file
from app.modules.storage.storage_publication import lock_publication_locator
from app.modules.work import service as work_service
from app.modules.work.contracts import JobContext, JobExecution, JobOutcome
from app.modules.work.jobs import TERMINAL_STATES, failure_of, safe_error, safe_item
from app.modules.work.jobs import jobs as registry
from app.modules.work.submission import nudge_after_commit
from app.schemas.inbox import (
    CaptureImageIntent,
    CaptureRecoveryRead,
    CaptureSessionCreate,
    CaptureSourceDraft,
    CaptureSourceStatusRead,
    CaptureUploadFileDeclaration,
    CaptureUploadSlotRead,
    CaptureUploadSlotsCreate,
    InboxAttentionRead,
    InboxItemCreate,
    InboxItemRead,
    InboxItemResultRead,
    InboxItemUpdate,
    InboxManifestRead,
)

logger = get_logger(__name__)

_inbox_manifest_adapter = TypeAdapter(InboxManifestRead)


def sanitize_source_url(value: str) -> str:
    try:
        raw_parts = urlsplit(value.strip())
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("url_invalid") from exc
    if raw_parts.username is not None or raw_parts.password is not None:
        # Userinfo is never a valid source URL credential.  Check the raw URL
        # before redaction so the durable boundary cannot silently turn
        # ``https://user:secret@host`` into a different, credential-free URL.
        raise ValueError("url_invalid")
    sanitized = redact_url(value)
    if sanitized == "[redacted-url]":
        raise ValueError("url_invalid")
    parts = urlsplit(sanitized)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("url_invalid")
    return sanitized


def _publication_key(url: str) -> str | None:
    identity = import_resolvers.publication_identity(url)
    if identity is None:
        return None
    return hashlib.sha256(f"{identity[0]}:{identity[1]}".encode()).hexdigest()


def _canonical_capture_source_url(
    provider: str, value: str, source_item_id: str | None
) -> str:
    """Canonicalize submitted and captured page evidence identically."""
    try:
        raw = urlsplit(value)
        if raw.username is not None or raw.password is not None:
            raise ValueError("credentials")
        if raw.query or raw.fragment:
            raise ValueError("query_or_fragment")
        return canonicalize_provider_url(provider, value, source_item_id)
    except (CaptureContractError, TypeError, ValueError) as exc:
        raise importer.ImportError_("capture_source_url_not_canonical") from exc


_DATA_UNREADABLE = "pending_import_data_unreadable"


def _stored_json(value: str, default: str, kind: type) -> Any:
    """Stored Pending Import JSON of ``kind``; damaged data raises, never reads empty.

    Reading damaged JSON as empty would import the wrong files, rewrite the
    manifest from nothing, or drop the requested tags, so actions refuse it.
    """
    try:
        result = json.loads(value or default)
    except ValueError:
        result = None
    if not isinstance(result, kind):
        raise OperationError(_DATA_UNREADABLE, kind=ErrorKind.UNPROCESSABLE)
    return result


def _json_dict(value: str) -> dict:
    return _stored_json(value, "{}", dict)


def requested_tags(value: str) -> list[str]:
    return [str(item) for item in _stored_json(value, "[]", list)]


def _capture_provider_label(item: InboxItem | None) -> str:
    """The provider label for capture metrics, recorded after the upload commits."""
    if item is None:
        return "unknown"
    try:
        source = _json_dict(item.manifest_json).get("source")
    except OperationError:
        logger.error("pending import %s has an unreadable manifest", item.id)
        return "unknown"
    provider = source.get("provider") if isinstance(source, dict) else None
    return str(provider) if provider else "unknown"


def selected_ids(value: str) -> list[str]:
    selected = _json_dict(value).get("selected_ids", [])
    return [str(item) for item in selected] if isinstance(selected, list) else []


def validate_import_selection(row: InboxItem, requested: list[str]) -> list[str]:
    """Resolve and validate an Inbox import selection without permissive fallback.

    Legacy manifests retain their historical selection behavior.  V2 manifests
    are different: once a caller supplies a non-empty selection, every ID must
    identify a file in that manifest.  A bad or mixed selection is rejected as
    one request so downstream staging cannot silently fall back to all files.
    Empty requests continue to use the manifest's documented default.
    """
    manifest = _json_dict(row.manifest_json)
    selected_value: Any = requested or manifest.get("selected_ids") or []
    if manifest.get("schema_version") in (2, 3) and not selected_value:
        files = manifest.get("files")
        selected_value = (
            [
                item["id"]
                for item in files
                if isinstance(item, dict) and isinstance(item.get("id"), str)
            ]
            if isinstance(files, list)
            else []
        )
    if not isinstance(selected_value, list):
        selected_value = []
    selected = list(selected_value)
    if manifest.get("schema_version") not in (2, 3) or not selected:
        return selected

    files = manifest.get("files")
    valid_ids = (
        {
            item.get("id")
            for item in files
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }
        if isinstance(files, list)
        else set()
    )
    string_selection = [item for item in selected if isinstance(item, str)]
    if (
        not valid_ids
        or len(string_selection) != len(selected)
        or len(string_selection) != len(set(string_selection))
        or any(not item or item not in valid_ids for item in string_selection)
    ):
        raise OperationError("file_selection_invalid", kind=ErrorKind.UNPROCESSABLE)
    return selected


def read(
    row: InboxItem,
    session: Session | None = None,
    results: list[InboxItemResult] | None = None,
) -> InboxItemRead:
    assert row.id is not None
    if results is None and session is not None and row.id is not None:
        results = session.exec(
            select(InboxItemResult)
            .where(InboxItemResult.inbox_item_id == row.id)
            .order_by(InboxItemResult.id)  # type: ignore[attr-defined]
        ).all()
    result_reads = [InboxItemResultRead.model_validate(item) for item in results or []]
    empty_manifest = {
        "kind": "model_files",
        "files": [],
        "selected_ids": [],
        "schema_version": 1,
    }
    # Damaged stored data stays untouched for recovery. The read marks the
    # row and returns a shape the Pending Imports client can safely render,
    # so one damaged row never hides the rest of the list.
    data_unreadable = False
    try:
        manifest_dict = _json_dict(row.manifest_json)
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
        tags = requested_tags(row.requested_tags_json)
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
        review_reason=row.review_reason,
        manifest=manifest,
        target_collection_id=row.target_collection_id,
        requested_tags=tags,
        data_unreadable=data_unreadable,
        job_id=row.job_id,
        resulting_model_id=row.resulting_model_id,
        results=result_reads,
        error_code=row.error_code,
        retryable=row.retryable,
        attempt_count=row.attempt_count,
        created_at=row.created_at,
        updated_at=row.updated_at,
        completed_at=row.completed_at,
        completion=row.completion,
    )


def require_visible(session: Session, user: User, item_id: int) -> InboxItem:
    row = session.get(InboxItem, item_id)
    if row is None or (not user.is_superuser and row.owner_user_id != user.id):
        raise OperationError("pending_import_not_found", kind=ErrorKind.NOT_FOUND)
    return row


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
    # Resolve attention states through their index before ordering by age.
    # Otherwise SQLite can walk later terminal rows seeking six decisions.
    projection = select(
        col(InboxItem.id),
        InboxItem.display_title,
        InboxItem.state,
        InboxItem.updated_at,
    )
    if not user.is_superuser:
        # Keep the owner check in each state lane as a boolean predicate.
        # An owner-index plan can otherwise scan every completed capture of
        # an unusually active account when the average owner history is small.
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


def list_visible(
    session: Session, user: User, *, include_completed: bool = True
) -> list[InboxItemRead]:
    stmt = select(InboxItem)
    stmt = stmt.where(InboxItem.state != InboxItemState.DISMISSED)
    if not user.is_superuser:
        stmt = stmt.where(InboxItem.owner_user_id == user.id)
    if not include_completed:
        stmt = stmt.where(InboxItem.state != InboxItemState.COMPLETED)
    rows = session.exec(
        stmt.order_by(col(InboxItem.updated_at).desc(), col(InboxItem.id).desc())  # type: ignore[attr-defined]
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


def prune_history(retention_days: int = 30) -> int:
    """Bound terminal capture history without recursively touching staging."""
    cutoff = utcnow() - timedelta(days=retention_days)
    with get_session_factory().scoped_session() as session:
        rows = session.exec(
            select(InboxItem).where(
                col(InboxItem.state).in_(
                    (InboxItemState.COMPLETED, InboxItemState.DISMISSED)
                ),
                InboxItem.updated_at < cutoff,
            )
        ).all()
        for row in rows:
            session.delete(row)
        session.commit()
        return len(rows)


def prune_expired_browser_leases() -> int:
    """Expire browser review items only after their exact lease is released."""
    from app.modules.storage.storage_deletion import process_storage_delete_intents

    with get_session_factory().scoped_session() as session:
        # A sequential capture may be abandoned before its first reservation.
        # It owns no bytes, so only expire the item; never sweep source paths.
        empty_captures = session.exec(
            select(InboxItem).where(
                InboxItem.source_kind == InboxSourceKind.BROWSER,
                InboxItem.state == InboxItemState.CAPTURED,
                col(InboxItem.capture_request_key).is_not(None),
                InboxItem.created_at
                <= utcnow() - timedelta(days=settings.staging_review_lease_days),
                ~select(CaptureUploadSlot.id)
                .where(CaptureUploadSlot.inbox_item_id == InboxItem.id)
                .exists(),
            )
        ).all()
        for row in empty_captures:
            row.state = InboxItemState.FAILED
            row.error_code = "staging_expired"
            row.retryable = False
            row.updated_at = utcnow()
            session.add(row)
        expired = session.exec(
            select(StagingLease).where(StagingLease.expires_at <= utcnow())
        ).all()
        browser_lease_ids = {
            lease.id: lease.inbox_item_id
            for lease in expired
            if lease.inbox_item_id is not None
        }
        expired_slot_item_ids: dict[int, bool] = {}
        for lease in expired:
            slot_id = (
                lease.capture_upload_slot_id or lease.capture_upload_slot_origin_id
            )
            if slot_id is None:
                continue
            slot = session.get(CaptureUploadSlot, slot_id)
            if slot is None:
                continue
            expired_slot_item_ids[slot.inbox_item_id] = (
                expired_slot_item_ids.get(slot.inbox_item_id, False)
                or lease.job_id is not None
            )
        expired_items = len(empty_captures)
        for inbox_item_id, job_owned in expired_slot_item_ids.items():
            row = session.get(InboxItem, inbox_item_id)
            if row is None or row.state in {
                InboxItemState.COMPLETED,
                InboxItemState.DISMISSED,
            }:
                continue
            # Enqueue first: source rows/leases disappear only with a durable
            # receipt-backed intent in this same transaction.
            if not _cleanup_capture_slots(session, row):
                continue
            row.state = InboxItemState.FAILED
            row.error_code = "staging_expired"
            # A browser-review expiry is terminal. A job-owned lease means an
            # interrupted import and remains retryable after exact cleanup.
            row.retryable = job_owned
            row.staging_key = None
            row.updated_at = utcnow()
            session.add(row)
            expired_items += 1
        staging_cleanup.prune_expired(session)
        for lease_id, inbox_item_id in browser_lease_ids.items():
            if session.get(StagingLease, lease_id) is not None:
                # An unlink failure deliberately retains its capacity charge.
                continue
            row = session.get(InboxItem, inbox_item_id)
            if row is None or row.state != InboxItemState.REVIEW:
                continue
            row.state = InboxItemState.FAILED
            row.error_code = "staging_expired"
            row.retryable = False
            row.staging_key = None
            row.updated_at = utcnow()
            session.add(row)
            expired_items += 1
        session.commit()
    # The processor runs only after the enqueue transaction committed.
    process_storage_delete_intents()
    return expired_items


def _require_target(session: Session, user: User, collection_id: int | None) -> None:
    if collection_id is None:
        if not user.is_superuser:
            raise OperationError(
                "root_collection_admin_required", kind=ErrorKind.FORBIDDEN
            )
        return
    rbac.require_collection_role(session, user, collection_id, CollectionRole.EDIT)
    collection = session.get(Collection, collection_id)
    if collection is None or collection.deleted_at is not None:
        raise OperationError("collection_not_found", kind=ErrorKind.NOT_FOUND)


def _open_captures_of_source(
    session: Session, user: User, source_url: str
) -> list[InboxItem]:
    """The user's live Pending Imports of this publication, serialized with creation."""
    # Serialize the publication check with creation, including on SQLite.
    session.exec(
        sql_update(User)
        .where(col(User.id) == user.id)
        .values(updated_at=col(User.updated_at))
        .execution_options(synchronize_session=False)
    )
    matches = col(InboxItem.source_url) == source_url
    identity = _publication_key(source_url)
    if identity:
        matches = or_(matches, col(InboxItem.source_identity_key) == identity)
    return list(
        session.exec(
            select(InboxItem)
            .where(
                InboxItem.owner_user_id == user.id,
                matches,
                col(InboxItem.state).not_in(
                    [InboxItemState.DISMISSED, InboxItemState.FAILED]
                ),
            )
            .order_by(col(InboxItem.id))
        ).all()
    )


def _is_unfinalized_browser_transfer(session: Session, row: InboxItem) -> bool:
    """A browser capture still waiting for the extension's bytes.

    A browser item in `captured` with a request key or capture slots belongs to
    an extension transfer. Without either it is a URL capture that the resolve
    Work Source is about to fetch, which is real pending work.
    """
    if row.source_kind != InboxSourceKind.BROWSER:
        return False
    if row.state != InboxItemState.CAPTURED:
        return False
    if row.capture_request_key is not None:
        return True
    return (
        session.exec(
            select(CaptureUploadSlot.id).where(
                CaptureUploadSlot.inbox_item_id == row.id
            )
        ).first()
        is not None
    )


def _capture_intent(
    session: Session,
    user: User,
    source_url: str,
    collection_id: int | None,
    intent: InboxImportIntent | None,
    import_again: bool,
) -> tuple[InboxImportIntent, InboxReviewReason | None]:
    reason = None
    if intent is not None:
        previous = _open_captures_of_source(session, user, source_url)
        abandoned = [
            row for row in previous if _is_unfinalized_browser_transfer(session, row)
        ]
        if abandoned and len(abandoned) == sum(
            row.state != InboxItemState.COMPLETED for row in previous
        ):
            # A transfer the extension never finalized blocks nothing: the
            # popup closed, a download failed or the selection changed. The
            # user's new capture replaces it through the exact slot and lease
            # release of an ordinary dismissal. Dismissal commits, which ends
            # the serialization below, so the check runs once more and refuses
            # anything that appeared in the gap.
            for row in abandoned:
                dismiss(session, row)
            previous = _open_captures_of_source(session, user, source_url)
        if any(row.state != InboxItemState.COMPLETED for row in previous):
            raise OperationError("capture_already_pending", kind=ErrorKind.CONFLICT)
        if previous and not import_again and intent == InboxImportIntent.IMPORT:
            reason = InboxReviewReason.ALREADY_IMPORTED
    if collection_id is not None:
        try:
            _require_target(session, user, collection_id)
        except OperationError as error:
            if intent != InboxImportIntent.IMPORT or error.kind not in {
                ErrorKind.FORBIDDEN,
                ErrorKind.NOT_FOUND,
            }:
                raise
            reason = InboxReviewReason.DESTINATION_NOT_EDITABLE
    return intent or InboxImportIntent.REVIEW, reason


def create(session: Session, user: User, payload: InboxItemCreate) -> InboxItem:
    if user.id is None:
        raise ValueError("not_authenticated")
    if payload.capture_source is not None:
        raise importer.ImportError_("user_file_required")
    source_url = sanitize_source_url(payload.url)
    source = _capture_source_draft(payload.capture_source, source_url)
    importer.validate_public_url(source_url)
    intent, reason = _capture_intent(
        session,
        user,
        source_url,
        payload.collection_id,
        payload.on_ready,
        payload.import_again,
    )
    title = safe_item(payload.title) if payload.title else None
    row = InboxItem(
        on_ready=intent,
        review_reason=reason,
        owner_user_id=user.id,
        source_kind=payload.source_kind,
        source_url=source_url,
        source_identity_key=_publication_key(source_url),
        source_hostname=urlsplit(source_url).hostname,
        display_title=title,
        target_collection_id=None
        if reason == InboxReviewReason.DESTINATION_NOT_EDITABLE
        else payload.collection_id,
        requested_tags_json=json.dumps(payload.tags[:100]),
        manifest_json=json.dumps(
            {"kind": "capture_upload_pending", "source": source.to_dict()}
            if source is not None
            else {},
            separators=(",", ":"),
        ),
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _capture_source_draft(
    value: CaptureSourceDraft | None, source_url: str
) -> CaptureSource | None:
    if value is None:
        return None
    raw = value.model_dump(mode="json")
    encoded = json.dumps(raw, separators=(",", ":")).encode()
    if len(encoded) > MAX_MANIFEST_BYTES:
        raise importer.ImportError_("capture_source_too_large")
    try:
        submitted = _canonical_capture_source_url(
            value.provider, source_url, value.source_item_id
        )
        captured = _canonical_capture_source_url(
            value.provider, value.canonical_url, value.source_item_id
        )
    except (KeyError, TypeError, ValueError, importer.ImportError_) as exc:
        raise importer.ImportError_("capture_source_url_mismatch") from exc
    if submitted != captured:
        raise importer.ImportError_("capture_source_url_mismatch")
    try:
        source = CaptureSource.from_dict(raw)
    except (ValueError, CaptureContractError) as exc:
        raise importer.ImportError_("capture_source_invalid") from exc
    try:
        submitted = _canonical_capture_source_url(
            source.provider, source_url, source.source_item_id
        )
        captured = _canonical_capture_source_url(
            source.provider, raw["canonical_url"], source.source_item_id
        )
    except (KeyError, TypeError) as exc:
        raise importer.ImportError_("capture_source_url_not_canonical") from exc
    if source.canonical_url not in {submitted, captured} or submitted != captured:
        raise importer.ImportError_("capture_source_url_mismatch")
    return source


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


def _capture_request_replay(
    session: Session, user: User, key: str, request_hash: str
) -> tuple[InboxItem, list[CaptureUploadSlot]] | None:
    row = session.exec(
        select(InboxItem).where(
            InboxItem.owner_user_id == user.id, InboxItem.capture_request_key == key
        )
    ).first()
    if row is None:
        return None
    if row.capture_request_hash != request_hash:
        raise OperationError("capture_request_conflict", kind=ErrorKind.CONFLICT)
    return row, list(
        session.exec(
            select(CaptureUploadSlot).where(CaptureUploadSlot.inbox_item_id == row.id)
        ).all()
    )


def create_capture_upload_slots(
    session: Session, user: User, payload: CaptureUploadSlotsCreate
) -> tuple[InboxItem, list[CaptureUploadSlot]]:
    if user.id is None:
        raise ValueError("not_authenticated")
    excluded = {"request_key"}
    if payload.on_ready is None:
        excluded.add("on_ready")
    if not payload.import_again:
        excluded.add("import_again")
    request_hash = hashlib.sha256(
        json.dumps(
            payload.model_dump(mode="json", exclude=excluded),
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    if payload.request_key is not None:
        replay = _capture_request_replay(
            session, user, payload.request_key, request_hash
        )
        if replay is not None:
            return replay
    source_url = sanitize_source_url(payload.source_url)
    source = _capture_source_draft(payload.capture_source, source_url)
    assert source is not None
    intent, reason = _capture_intent(
        session,
        user,
        source_url,
        payload.collection_id,
        payload.on_ready,
        payload.import_again,
    )
    files = [
        {
            "id": item.id,
            "name": Path(item.filename.replace("\\", "/")).name,
            "file_type": Path(item.filename).suffix.lower().lstrip("."),
            "size": item.size_bytes,
        }
        for item in payload.files
    ]
    try:
        manifest = CaptureManifestV2.from_dict(
            {
                "schema_version": 2,
                "kind": "model_files",
                "source": source.to_dict(),
                "files": files,
                "selected_ids": [item["id"] for item in files],
            }
        ).to_dict()
    except CaptureContractError as exc:
        raise importer.ImportError_("capture_manifest_invalid") from exc
    row = InboxItem(
        on_ready=intent,
        review_reason=reason,
        capture_request_key=payload.request_key,
        capture_request_hash=request_hash if payload.request_key is not None else None,
        owner_user_id=user.id,
        source_kind=InboxSourceKind.BROWSER,
        source_url=source_url,
        source_identity_key=_publication_key(source_url),
        source_hostname=urlsplit(source_url).hostname,
        display_title=safe_item(payload.title) if payload.title else None,
        state=InboxItemState.CAPTURED,
        manifest_json=json.dumps(manifest, separators=(",", ":")),
        target_collection_id=None
        if reason == InboxReviewReason.DESTINATION_NOT_EDITABLE
        else payload.collection_id,
        requested_tags_json=json.dumps(payload.tags[:100]),
    )
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError:
        if payload.request_key is None:
            raise
        replay = _capture_request_replay(
            session, user, payload.request_key, request_hash
        )
        if replay is None:
            raise
        return replay
    assert row.id is not None
    slots: list[CaptureUploadSlot] = []
    declarations: list[tuple[Literal["file", "cover"], Any, str | None]] = [
        ("file", item, item.id) for item in payload.files
    ]
    if payload.cover is not None:
        declarations.append(("cover", payload.cover, None))
    for role, item, source_file_id in declarations:
        slots.append(
            _reserve_capture_slot(session, user, row.id, item, role, source_file_id)
        )
    session.commit()
    session.refresh(row)
    return row, slots


def _reserve_capture_slot(
    session: Session,
    user: User,
    item_id: int,
    declaration: CaptureUploadFileDeclaration,
    role: Literal["file", "cover"],
    source_file_id: str | None,
    image_position: int | None = None,
) -> CaptureUploadSlot:
    if user.id is None:
        raise ValueError("not_authenticated")
    filename = Path(declaration.filename.replace("\\", "/")).name
    if not filename:
        raise importer.ImportError_("filename_required")
    slot = CaptureUploadSlot(
        id=uuid.uuid4().hex,
        inbox_item_id=item_id,
        role=role,
        source_file_id=source_file_id,
        image_position=image_position,
        filename=filename,
        media_type=declaration.media_type.lower(),
        size_bytes=declaration.size_bytes,
        sha256=declaration.sha256,
        storage_key=get_backend().capture_upload_slot_key(uuid.uuid4().hex),
    )
    session.add(slot)
    session.flush()
    assert slot.storage_key is not None
    staging_leases.create_capture_slot_lease(
        session,
        slot_id=slot.id,
        owner_user_id=user.id,
        destination_key=slot.storage_key,
        size_bytes=slot.size_bytes,
        sha256=slot.sha256,
    )
    return slot


def _check_capture_cover_replay(
    slots: list[CaptureUploadSlot], declaration: CaptureUploadFileDeclaration | None
) -> None:
    # A reload cannot restore the local File. Omission retains the original slot;
    # a newly selected cover must match it, never silently replace confirmed bytes.
    if declaration is None:
        return
    cover = next((slot for slot in slots if slot.role == "cover"), None)
    if cover is None or (
        cover.filename,
        cover.size_bytes,
        cover.sha256,
        cover.media_type,
    ) != (
        declaration.filename,
        declaration.size_bytes,
        declaration.sha256,
        declaration.media_type.lower(),
    ):
        raise OperationError("capture_request_conflict", kind=ErrorKind.CONFLICT)


def start_capture_session(
    session: Session, user: User, payload: CaptureSessionCreate
) -> InboxItem:
    if user.id is None:
        raise ValueError("not_authenticated")
    if payload.cover is not None and payload.gallery is not None:
        raise ValueError("cover_and_gallery_are_exclusive")
    if payload.cover is not None:
        _validate_capture_image(payload.cover)
    gallery = payload.gallery or []
    if len({image.id for image in gallery}) != len(gallery):
        raise ValueError("duplicate_capture_image_id")
    for image in gallery:
        if image.name in {".", ".."} or any(
            char in image.name for char in ("/", "\\", "\x00")
        ):
            raise ValueError("invalid_capture_filename")
    for file in payload.files:
        if file.name in {".", ".."} or any(
            char in file.name for char in ("/", "\\", "\x00")
        ):
            raise ValueError("invalid_capture_filename")
    source_url = sanitize_source_url(payload.source_url)
    source = _capture_source_draft(payload.capture_source, source_url)
    assert source is not None
    manifest = parse_capture_manifest(
        {
            "schema_version": payload.schema_version,
            **(
                {
                    "profiles": {
                        key: profile.model_dump(
                            exclude_none=True, exclude_defaults=True
                        )
                        for key, profile in payload.profiles.items()
                    }
                }
                if payload.profiles is not None
                else {}
            ),
            "kind": "model_files",
            "source": source.to_dict(),
            "files": [file.model_dump() for file in payload.files],
            "selected_ids": [file.id for file in payload.files],
        }
    )
    # Reopening a page may change its title or estimates. Keep the first
    # snapshot for this request; only publication and file identities bind replay.
    request_hash = hashlib.sha256(
        json.dumps(
            {
                "source": [
                    source.provider,
                    source.source_item_id or source.canonical_url,
                ],
                **(
                    {"gallery": [image.model_dump() for image in gallery]}
                    if payload.gallery is not None
                    else {}
                ),
                "files": sorted(
                    [(file.id, file.name, file.file_type) for file in manifest.files]
                ),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    replay = _capture_request_replay(session, user, payload.request_key, request_hash)
    if replay is not None:
        _check_capture_cover_replay(replay[1], payload.cover)
        return replay[0]
    intent, reason = _capture_intent(
        session,
        user,
        source_url,
        payload.collection_id,
        payload.on_ready,
        payload.import_again,
    )
    row = InboxItem(
        on_ready=intent,
        review_reason=reason,
        owner_user_id=user.id,
        target_collection_id=None
        if reason == InboxReviewReason.DESTINATION_NOT_EDITABLE
        else payload.collection_id,
        requested_tags_json=json.dumps(payload.tags),
        source_kind=InboxSourceKind.BROWSER,
        source_url=source_url,
        source_identity_key=_publication_key(source_url),
        source_hostname=urlsplit(source_url).hostname,
        display_title=payload.title,
        state=InboxItemState.CAPTURED,
        manifest_json=json.dumps(manifest.to_dict()),
        capture_request_key=payload.request_key,
        capture_request_hash=request_hash,
        gallery_json=json.dumps([image.model_dump() for image in gallery]),
    )
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
            assert row.id is not None
            if payload.cover is not None:
                _reserve_capture_slot(
                    session, user, row.id, payload.cover, "cover", None
                )
    except IntegrityError:
        replay = _capture_request_replay(
            session, user, payload.request_key, request_hash
        )
        if replay is None:
            raise
        _check_capture_cover_replay(replay[1], payload.cover)
        return replay[0]
    session.commit()
    return row


def _validate_capture_image(declaration: CaptureUploadFileDeclaration) -> None:
    if (
        declaration.size_bytes > 15 * 1024 * 1024
        or declaration.media_type.lower()
        not in {"image/png", "image/jpeg", "image/webp", "image/gif"}
        or declaration.filename in {".", ".."}
        or any(char in declaration.filename for char in ("/", "\\", "\x00"))
    ):
        raise ValueError("invalid_cover_image")


def declare_capture_file(
    session: Session,
    user: User,
    item_id: int,
    declaration: CaptureUploadFileDeclaration,
) -> CaptureUploadSlot:
    return _declare_capture_object(session, user, item_id, declaration)


def declare_capture_image(
    session: Session,
    user: User,
    item_id: int,
    position: int,
    declaration: CaptureUploadFileDeclaration,
) -> CaptureUploadSlot:
    return _declare_capture_object(
        session, user, item_id, declaration, image_position=position
    )


def _declare_capture_object(
    session: Session,
    user: User,
    item_id: int,
    declaration: CaptureUploadFileDeclaration,
    *,
    image_position: int | None = None,
) -> CaptureUploadSlot:
    if user.id is None:
        raise ValueError("not_authenticated")
    if declaration.size_bytes > settings.max_upload_bytes:
        raise ValueError("file_too_large")
    row = require_visible(session, user, item_id)
    if row.owner_user_id != user.id:
        raise OperationError("pending_import_not_found", kind=ErrorKind.NOT_FOUND)
    if (
        row.state != InboxItemState.CAPTURED
        or row.source_kind != InboxSourceKind.BROWSER
    ):
        raise OperationError("capture_upload_not_finalizable", kind=ErrorKind.CONFLICT)
    if (
        ensure_utc(row.created_at) + timedelta(days=settings.staging_review_lease_days)
        <= utcnow()
    ):
        raise OperationError("staging_expired", kind=ErrorKind.CONFLICT)
    if image_position is None:
        manifest = parse_capture_manifest(_json_dict(row.manifest_json))
        expected = next(
            (file for file in manifest.files if file.id == declaration.id), None
        )
        identity = CaptureUploadSlot.source_file_id == declaration.id
    else:
        _validate_capture_image(declaration)
        gallery = [
            CaptureImageIntent.model_validate(image)
            for image in json.loads(row.gallery_json)
        ]
        expected = (
            gallery[image_position] if 0 <= image_position < len(gallery) else None
        )
        identity = CaptureUploadSlot.image_position == image_position
    if (
        expected is None
        or expected.id != declaration.id
        or expected.name != declaration.filename
    ):
        raise OperationError("capture_request_conflict", kind=ErrorKind.CONFLICT)
    existing = session.exec(
        select(CaptureUploadSlot).where(
            CaptureUploadSlot.inbox_item_id == row.id, identity
        )
    ).first()
    if existing is not None:
        if (
            existing.filename,
            existing.size_bytes,
            existing.sha256,
            existing.media_type,
        ) != (
            declaration.filename,
            declaration.size_bytes,
            declaration.sha256,
            declaration.media_type.lower(),
        ):
            raise OperationError("capture_request_conflict", kind=ErrorKind.CONFLICT)
        return existing
    backend = get_backend()
    slot = CaptureUploadSlot(
        id=uuid.uuid4().hex,
        inbox_item_id=item_id,
        role="file" if image_position is None else "cover",
        source_file_id=declaration.id if image_position is None else None,
        image_position=image_position,
        filename=declaration.filename,
        media_type=declaration.media_type.lower(),
        size_bytes=declaration.size_bytes,
        sha256=declaration.sha256,
        storage_key=backend.capture_upload_slot_key(uuid.uuid4().hex),
    )
    try:
        with session.begin_nested():
            session.add(slot)
            session.flush()
    except IntegrityError:
        concurrent = session.exec(
            select(CaptureUploadSlot).where(
                CaptureUploadSlot.inbox_item_id == item_id,
                identity,
            )
        ).first()
        if concurrent is None:
            raise
        if (
            concurrent.filename,
            concurrent.sha256,
            concurrent.size_bytes,
            concurrent.media_type,
        ) != (
            declaration.filename,
            declaration.sha256,
            declaration.size_bytes,
            declaration.media_type.lower(),
        ):
            raise OperationError(
                "capture_request_conflict", kind=ErrorKind.CONFLICT
            ) from None
        return concurrent
    assert slot.storage_key is not None
    staging_leases.create_capture_slot_lease(
        session,
        slot_id=slot.id,
        owner_user_id=user.id,
        destination_key=slot.storage_key,
        size_bytes=slot.size_bytes,
        sha256=slot.sha256,
    )
    session.commit()
    return slot


def capture_recovery(session: Session, user: User, item_id: int) -> CaptureRecoveryRead:
    row = require_visible(session, user, item_id)
    # Paired importers can recover their own captures, including for administrators.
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
    # This importer-specific projection never discloses library IDs. The signed-in
    # review page resolves results using its normal library authority.
    item = read(row, results=[]).model_copy(update={"resulting_model_id": None})
    return CaptureRecoveryRead(
        item=item,
        slots=[slot_read(slot) for slot in slots],
        expires_at=expiry,
        recoverable=recoverable,
    )


def capture_source_status(
    session: Session, user: User, source_url: str, *, limit: int = 20
) -> list[CaptureSourceStatusRead]:
    canonical = sanitize_source_url(source_url)
    identity = _publication_key(canonical)
    matches = InboxItem.source_url == canonical
    if identity is not None:
        matches = or_(InboxItem.source_identity_key == identity, matches)
    rows = session.exec(
        select(InboxItem)
        .where(
            InboxItem.owner_user_id == user.id,
            matches,
            InboxItem.state != InboxItemState.DISMISSED,
        )
        .order_by(col(InboxItem.updated_at).desc(), col(InboxItem.id).desc())
        .limit(limit)
    ).all()
    return [
        CaptureSourceStatusRead(
            id=row.id,
            state=row.state,
            completion=row.completion,
            updated_at=row.updated_at,
            resulting_model_id=row.resulting_model_id,
        )
        for row in rows
        if row.id is not None
    ]


def require_capture_slot(
    session: Session, user: User, slot_id: str
) -> CaptureUploadSlot:
    slot = session.get(CaptureUploadSlot, slot_id)
    if slot is None:
        raise OperationError("capture_upload_slot_not_found", kind=ErrorKind.NOT_FOUND)
    row = session.get(InboxItem, slot.inbox_item_id)
    if row is None or (not user.is_superuser and row.owner_user_id != user.id):
        raise OperationError("capture_upload_slot_not_found", kind=ErrorKind.NOT_FOUND)
    return slot


def upload_capture_slot(
    session: Session,
    slot: CaptureUploadSlot,
    *,
    stream: BinaryIO,
    media_type: str | None,
    staged_path: Path | None = None,
) -> CaptureUploadSlot:
    """Validate the lease-owned spool before publishing its receipt.

    Direct service callers stream into the same deterministic, inode-bound
    spool used by the HTTP request handler.  There is deliberately no
    anonymous request/service temporary file for capture slots.
    """
    item = session.get(InboxItem, slot.inbox_item_id)
    if item is None or item.state != InboxItemState.CAPTURED:
        raise ValueError("capture_upload_slot_not_uploadable")
    if media_type is None or media_type.split(";", 1)[0].lower() != slot.media_type:
        raise ValueError("capture_upload_media_type_mismatch")
    temporary: Path | None = staged_path
    try:
        if temporary is None:
            temporary = staging_leases.prepare_capture_slot_staging(
                session, slot_id=slot.id
            )
            temporary, size, actual_sha256 = staging_leases.stage_capture_slot_stream(
                session,
                slot_id=slot.id,
                stream=stream,
                max_bytes=settings.max_upload_bytes,
            )
        else:
            expected = staging_leases.capture_slot_staging_path(slot.id)
            if temporary != expected:
                raise ValueError("capture_upload_staging_path_invalid")
            # The request boundary has already consumed the stream. Validate
            # the exact lease-owned inode and hash it once before publication.
            lease = staging_leases._capture_slot_lease(session, slot.id)
            if staging_leases._matching_capture_staging_path(lease) is None:
                raise ValueError("capture_upload_staging_collision")
            digest = hashlib.sha256()
            size = 0
            with temporary.open("rb") as incoming:
                while chunk := incoming.read(1024 * 1024):
                    size += len(chunk)
                    digest.update(chunk)
            actual_sha256 = digest.hexdigest()
        if size != slot.size_bytes:
            raise ValueError("capture_upload_size_mismatch")
        if actual_sha256 != slot.sha256:
            raise ValueError("capture_upload_sha256_mismatch")
        if slot.role == "cover":
            if (
                slot.media_type
                not in {"image/jpeg", "image/png", "image/webp", "image/gif"}
                or size > 15 * 1024 * 1024
            ):
                raise ValueError("capture_cover_invalid")
            # Validate dimensions/decoder safety now. Final WebP normalization is
            # deferred until the provenance source exists after artifact import.
            process_source_cover_upload(temporary.read_bytes(), slot.media_type)
        if slot.state == CaptureUploadSlotState.UPLOADED:
            return slot
        if slot.state != CaptureUploadSlotState.PENDING or not slot.storage_key:
            raise ValueError("capture_upload_slot_not_uploadable")
        backend = get_backend()
        # A prior process may have published the exact object and died before it
        # could commit the slot receipt. Reconcile that durable intent before a
        # create-only retry; a collision is never resolved by deleting blindly.
        if staging_leases.reconcile_capture_slot(session, backend, slot):
            session.commit()
            session.refresh(slot)
            return slot
        try:
            candidate = prepare_file(
                session,
                backend,
                slot.storage_key,
                temporary,
                object_kind="capture_upload_slot",
                sha256=slot.sha256,
            )
        except StorageCollisionError:
            # The only object eligible for adoption is this slot's exact
            # declared key and content.  A foreign/mismatched collision
            # remains untouched and the pending lease remains retryable.
            if not staging_leases.reconcile_capture_slot(session, backend, slot):
                raise
            session.commit()
            session.refresh(slot)
            return slot
        receipt = candidate.receipt
        if receipt.size != slot.size_bytes:
            session.rollback()
            abandon_publication(session, candidate)
            raise ValueError("capture_upload_size_mismatch")
        try:
            slot.state = CaptureUploadSlotState.UPLOADED
            slot.receipt_json = _receipt_json(receipt)
            slot.uploaded_at = utcnow()
            slot.updated_at = utcnow()
            session.add(slot)
            staging_leases.record_capture_slot_receipt(
                session, slot_id=slot.id, receipt=receipt
            )
            # Publication and the spool ownership transition are one durable
            # caller transaction. The exact inode is removed before commit;
            # a failed commit rolls the rows back and the backend receipt is
            # rolled back by the exception path.
            if not staging_leases.remove_capture_slot_staging(session, slot_id=slot.id):
                raise ValueError("capture_upload_staging_cleanup_failed")
            session.flush()
            adopt_publication(session, candidate)
            session.commit()
            session.refresh(slot)
            item = session.get(InboxItem, slot.inbox_item_id)
            record_capture_operation(
                _capture_provider_label(item),
                "upload_slots",
                "success",
                0.0,
                uploaded_bytes=size,
            )
            return slot
        except Exception:
            session.rollback()
            abandon_publication(session, candidate)
            raise
    finally:
        # Error paths are also responsible for their exact owned spool. A
        # foreign replacement/collision makes this a no-op by design.
        if temporary is not None:
            try:
                if staging_leases.remove_capture_slot_staging(session, slot_id=slot.id):
                    session.commit()
            except Exception:  # noqa: BLE001 - cleanup must not mask the upload outcome
                session.rollback()
                logger.warning(
                    "capture slot staging cleanup failed slot_id=%s",
                    slot.id,
                    exc_info=True,
                )


def _receipt_json(receipt: CreationReceipt) -> str:
    return json.dumps(
        {
            "key": receipt.key,
            "size": receipt.size,
            "token": receipt.token,
            "backend": receipt.backend,
            "namespace": receipt.namespace,
            "etag": receipt.etag,
            "version_id": receipt.version_id,
            "device": receipt.device,
            "inode": receipt.inode,
            "ctime_ns": receipt.ctime_ns,
            # The receipt is the binding captured at publication time. Never
            # derive this from the currently configured backend: a provider
            # switch between upload and cleanup must fail closed, not relabel
            # the object as belonging to its replacement.
            "provider_ref": receipt.provider_ref,
        },
        sort_keys=True,
    )


def _receipt_from_json(value: str | None) -> CreationReceipt | None:
    try:
        return CreationReceipt(**json.loads(value or ""))
    except TypeError, ValueError:
        return None


def _cleanup_capture_slots(
    session: Session,
    row: InboxItem,
    *,
    durable_only: bool = False,
    cover_candidates: tuple[source_covers.SourceCoverCandidate, ...] = (),
) -> bool:
    """Release exact slot receipts only after the whole inbox job is terminal.

    Every refusal is logged with its reason: the caller maps it to a bounded
    code such as ``staging_cleanup_failed``, which alone cannot say why.
    """
    if row.id is None:
        return False

    def refuse(reason: str) -> bool:
        logger.warning(
            "capture upload cleanup refused inbox_item_id=%s reason=%s",
            row.id,
            reason,
        )
        return False

    # Claim and release share Job -> Inbox authority. An older execution's
    # receipt remains a source custodian until its descriptor is closed.
    if row.job_id is not None:
        job = registry.lock_execution(session, row.job_id)
        if job is None or job.state not in TERMINAL_STATES:
            return refuse("capture import job is not terminal")
    current_binding = session.exec(
        select(InboxItem.job_id).where(InboxItem.id == row.id).with_for_update()
    ).first()
    if current_binding != row.job_id:
        return refuse("capture import job changed")
    active_source = session.exec(
        select(IngestionScratchWindow.id)
        .join(Job, col(Job.id) == col(IngestionScratchWindow.origin_job_id))
        .where(Job.subject_key == f"inbox_item/{row.id}")
        .limit(1)
    ).first()
    if active_source is not None:
        return refuse("capture import still reads its source")
    slots = list(
        session.exec(
            select(CaptureUploadSlot).where(CaptureUploadSlot.inbox_item_id == row.id)
        )
    )
    backend = get_backend()
    # Where storage keeps file identity, the receipt proves each object now
    # and again when the delete worker removes it. FUSE, virtiofs and network
    # volumes cannot keep it, so a receipt never matches there. Their objects
    # are proven by the SHA-256 the upload was verified against instead: the
    # worker re-checks it inside its quarantine and retains changed bytes.
    deletion_tier = receipt_deletion_tier(backend)
    existing_intent_ids = {
        intent.id for intent in session.exec(select(StorageDeleteIntent)).all()
    }
    created_intents: list[StorageDeleteIntent] = []
    validated_receipts: list[tuple[str, str, CreationReceipt]] = []
    try:
        # Do not relinquish any slot ownership until every deletion intent is
        # durable. Compensate intents made in this caller transaction on a
        # later failure, rather than using a SQLite SAVEPOINT (whose release
        # can commit an otherwise rollbackable implicit transaction).
        for slot in slots:
            lease = session.exec(
                select(StagingLease).where(
                    (StagingLease.capture_upload_slot_id == slot.id)
                    | (StagingLease.capture_upload_slot_origin_id == slot.id)
                )
            ).first()
            if lease is None:
                raise ValueError("capture upload slot lease missing")
            if durable_only and (
                slot.state != CaptureUploadSlotState.UPLOADED
                or lease.device is not None
                or lease.inode is not None
            ):
                # A terminal completion holds domain authority. Partial spools
                # and missing receipts stay with their durable staging owner;
                # recovery performs their provider/filesystem work separately.
                raise ValueError("capture upload cleanup requires recovery")
            if slot.state != CaptureUploadSlotState.UPLOADED:
                # A crash can leave bytes published while both receipt columns
                # are still empty. Reconcile before considering the slot safe
                # to remove. If no object exists, the durable intent is clean;
                # if an object exists but cannot be adopted, keep ownership.
                recovered = staging_leases.reconcile_capture_slot(
                    session, backend, slot
                )
                if (
                    not recovered
                    and slot.storage_key
                    and backend.object_info(slot.storage_key) is not None
                ):
                    raise ValueError("capture upload receipt missing")
            # A pending request can die after writing the deterministic spool
            # but before publication. Release that exact inode before its
            # lease/slot rows are removed; replacements remain untouched.
            # The lease may already belong to the background job, in which
            # case capture_upload_slot_id is intentionally NULL and the
            # origin column is the only durable slot identity left. Passing
            # the exact row avoids looking it up through the pre-import owner.
            if not durable_only and not staging_leases.remove_capture_slot_staging(
                session, lease=lease
            ):
                raise ValueError("capture upload staging cleanup failed")
            receipt = _receipt_from_json(slot.receipt_json)
            if slot.state != CaptureUploadSlotState.UPLOADED:
                continue
            if receipt is None:
                raise ValueError("capture upload receipt missing")
            expected_namespace = backend.namespace_for(receipt.key)
            expected_ref = provider_ref_for_backend(
                backend, namespace=expected_namespace
            )
            if (
                receipt.backend != backend.backend_name
                or receipt.namespace != expected_namespace
                or receipt.provider_ref not in (None, expected_ref)
            ):
                raise ValueError("capture upload receipt provider mismatch")
            if (
                not durable_only
                and deletion_tier is StorageTier.VERIFIED
                and not backend.creation_matches(receipt)
            ):
                raise ValueError("capture upload receipt no longer matches")
            validated_receipts.append(
                (slot.id, slot.sha256, replace(receipt, provider_ref=expected_ref))
            )
        # Lock all domain owners before acquiring any locator anchor. Their
        # deletion happens only after every exact outbox insert succeeds, so
        # a failed later insert leaves the original slot/lease rows intact.
        session.flush()
        session.exec(
            select(CaptureUploadSlot)
            .where(CaptureUploadSlot.inbox_item_id == row.id)
            .with_for_update()
        ).all()
        for slot in slots:
            session.exec(
                select(StagingLease)
                .where(
                    (StagingLease.capture_upload_slot_id == slot.id)
                    | (StagingLease.capture_upload_slot_origin_id == slot.id)
                )
                .with_for_update()
            ).all()
        if cover_candidates:
            receipts = [receipt for _slot_id, _sha256, receipt in validated_receipts]
            for candidate in cover_candidates:
                receipts.append(candidate.publication.receipt)
                if candidate.previous is not None:
                    receipts.append(candidate.previous.receipt)
            for receipt in sorted(
                receipts,
                key=lambda receipt: (receipt.backend, receipt.namespace, receipt.key),
            ):
                lock_publication_locator(
                    session,
                    backend=receipt.backend,
                    namespace=receipt.namespace,
                    key=receipt.key,
                )
        # Every probe/spool operation and domain mutation above precedes the
        # first storage anchor. Attach only validated exact receipts below.
        for slot_id, sha256, receipt in sorted(
            validated_receipts,
            key=lambda item: (item[2].backend, item[2].namespace, item[2].key),
        ):
            intent = enqueue_prevalidated_receipt(
                session,
                receipt,
                object_kind="capture_upload_slot",
                sha256=sha256,
                resource_kind="capture_upload_slot",
                resource_id=slot_id,
                authorization=deletion_tier,
            )
            if intent.id not in existing_intent_ids:
                created_intents.append(intent)
        for slot in slots:
            lease = session.exec(
                select(StagingLease).where(
                    (StagingLease.capture_upload_slot_id == slot.id)
                    | (StagingLease.capture_upload_slot_origin_id == slot.id)
                )
            ).first()
            if lease is not None:
                session.delete(lease)
        # Flush lease removals before deleting their parent slots; on SQLite
        # the slot FK cascade otherwise races the ORM's pending lease DELETE.
        session.flush()
        for slot in slots:
            session.delete(slot)
        session.flush()
        # Keep caller-held slot objects usable after the commit. SQLAlchemy
        # expires persistent instances on commit; an object whose row was
        # intentionally deleted would otherwise raise ObjectDeletedError when
        # a request/test reads its already-known id for a postcondition.
        for slot in slots:
            session.expunge(slot)
    except Exception as exc:
        for intent in created_intents:
            session.delete(intent)
        session.flush()
        logger.warning(
            "capture upload cleanup refused inbox_item_id=%s reason=%s",
            row.id,
            exc,
            # A refusal raised here names its reason; anything else is a fault.
            exc_info=not isinstance(exc, ValueError),
        )
        return False
    return True


def _attach_capture_cover(
    session: Session, row: InboxItem, *, position: int = 0
) -> source_covers.SourceCoverCandidate | bool | None:
    """Normalize a durable optional cover only after provenance has been attached."""
    if row.id is None or row.resulting_model_id is None:
        return True
    cover = session.exec(
        select(CaptureUploadSlot).where(
            CaptureUploadSlot.inbox_item_id == row.id,
            CaptureUploadSlot.role == "cover",
            (CaptureUploadSlot.image_position == position)
            | ((CaptureUploadSlot.image_position.is_(None)) & (position == 0)),
            CaptureUploadSlot.state == CaptureUploadSlotState.UPLOADED,
        )
    ).first()
    if cover is None or not cover.storage_key:
        return True
    manifest = _json_dict(row.manifest_json)
    source_raw = manifest.get("source")
    provider = source_raw.get("provider") if isinstance(source_raw, dict) else None
    source_item_id = (
        source_raw.get("source_item_id") if isinstance(source_raw, dict) else None
    )
    canonical_url = (
        source_raw.get("canonical_url") if isinstance(source_raw, dict) else None
    )
    if (
        provider is not None
        and not isinstance(provider, str)
        or source_item_id is not None
        and not isinstance(source_item_id, str)
        or not isinstance(canonical_url, str)
    ):
        return False
    query = select(ModelProvenanceSource).where(
        ModelProvenanceSource.model_id == row.resulting_model_id,
        ModelProvenanceSource.canonical_url == canonical_url,
    )
    if isinstance(provider, str):
        query = query.where(ModelProvenanceSource.provider == provider)
    if source_item_id is not None:
        exact = session.exec(
            query.where(ModelProvenanceSource.source_item_id == source_item_id)
        ).all()
        # Older provenance rows may predate source-item IDs. The canonical URL
        # remains a safe fallback only when it identifies exactly one source.
        sources = exact or session.exec(query).all()
    else:
        sources = session.exec(query).all()
    if len(sources) != 1 or sources[0].id is None:
        return False
    source = sources[0]
    assert source.id is not None
    backend = get_backend()
    data = backend.read_bytes(cover.storage_key)
    width = int(settings.model_thumbnail_width)
    result = source_covers.prepare_candidate(
        session,
        backend,
        provenance_source_id=source.id,
        actor_id=row.owner_user_id,
        data=data,
        content_type=cover.media_type,
        position=position,
        minimum_frame=(width, round(width * 3 / 4)),
    )
    # Test doubles and legacy adapters may acknowledge without returning the
    # ownership write; production publication always returns it.
    return result if isinstance(result, source_covers.SourceCoverCandidate) else True


def _prepare_stale_gallery(
    session: Session, cover_writes: list[source_covers.SourceCoverCandidate]
) -> list[source_covers.StaleSourceImage]:
    """Images an earlier capture left past this capture's gallery.

    Only a source whose cover this capture replaced is trimmed: a capture that
    carried no images leaves the earlier gallery in place.
    """
    counts: dict[int, int] = {}
    for candidate in cover_writes:
        source_id = candidate.provenance_source_id
        counts[source_id] = max(counts.get(source_id, 0), candidate.position + 1)
    replaced = {
        candidate.provenance_source_id
        for candidate in cover_writes
        if candidate.position == 0
    }
    backend = get_backend()
    return [
        stale
        for source_id in sorted(replaced)
        for stale in source_covers.prepare_stale_images(
            session,
            backend,
            provenance_source_id=source_id,
            image_count=counts[source_id],
        )
    ]


def finalize_capture_upload(session: Session, user: User, item_id: int) -> InboxItem:
    row = require_visible(session, user, item_id)
    if row.source_kind == InboxSourceKind.BROWSER and row.state in {
        InboxItemState.REVIEW,
        InboxItemState.IMPORTING,
        InboxItemState.COMPLETED,
    }:
        return row
    if (
        row.state != InboxItemState.CAPTURED
        or row.source_kind != InboxSourceKind.BROWSER
    ):
        raise OperationError("capture_upload_not_finalizable", kind=ErrorKind.CONFLICT)
    if not capture_recovery(session, user, item_id).recoverable:
        raise OperationError("staging_expired", kind=ErrorKind.CONFLICT)
    slots = list(
        session.exec(
            select(CaptureUploadSlot).where(CaptureUploadSlot.inbox_item_id == row.id)
        )
    )
    manifest = parse_capture_manifest(_json_dict(row.manifest_json))
    expected_ids = {file.id for file in manifest.files}
    actual_ids = {slot.source_file_id for slot in slots if slot.role == "file"}
    gallery = json.loads(row.gallery_json)
    image_positions = {
        slot.image_position for slot in slots if slot.image_position is not None
    }
    images_complete = image_positions == set(range(len(gallery))) and all(
        slot.image_position is None or slot.state == CaptureUploadSlotState.UPLOADED
        for slot in slots
    )
    uploaded_ids = {
        slot.source_file_id
        for slot in slots
        if slot.role == "file" and slot.state == CaptureUploadSlotState.UPLOADED
    }
    if (
        not images_complete
        or actual_ids != expected_ids
        or uploaded_ids != expected_ids
    ):
        if (
            row.on_ready != InboxImportIntent.IMPORT
            or not images_complete
            or not uploaded_ids
        ):
            raise OperationError(
                "capture_upload_slots_incomplete", kind=ErrorKind.CONFLICT
            )
        partial = manifest.to_dict()
        partial["files"] = [
            file for file in partial["files"] if file["id"] in uploaded_ids
        ]
        partial["selected_ids"] = [file["id"] for file in partial["files"]]
        if partial.get("profiles") is not None:
            partial["profiles"] = {
                key: profile
                for key, profile in partial["profiles"].items()
                if key in uploaded_ids
            }
        row.manifest_json = json.dumps(parse_capture_manifest(partial).to_dict())
        row.review_reason = InboxReviewReason.FILES_NEED_REVIEW
        row.error_code = "capture_upload_slots_incomplete"
    row.state = InboxItemState.REVIEW
    row.updated_at = utcnow()
    _finish_ready_capture(session, row)
    session.refresh(row)
    return row


def create_browser_upload(
    session: Session,
    user: User,
    *,
    source_url: str,
    title: str | None,
    capture_source: str | None,
    filename: str,
    stream: BinaryIO,
) -> InboxItem:

    with CapacityManager(get_session_factory()).hold(
        f"browser-upload:{uuid.uuid4().hex}",
        [
            CapacityResource.for_path(
                settings.incoming_dir, settings.max_upload_bytes, role="browser upload"
            )
        ],
    ):
        return _create_browser_upload(
            session,
            user,
            source_url=source_url,
            title=title,
            capture_source=capture_source,
            filename=filename,
            stream=stream,
        )


def _create_browser_upload(
    session: Session,
    user: User,
    *,
    source_url: str,
    title: str | None,
    capture_source: str | None,
    filename: str,
    stream: BinaryIO,
) -> InboxItem:
    """Durably stage browser-selected bytes without reusing browser credentials.

    The source URL is metadata only: the server deliberately never resolves or
    fetches MakerWorld. The extension transfers the selected bytes while its
    browser tab owns the site session.
    """
    if user.id is None:
        raise ValueError("not_authenticated")
    clean_url = sanitize_source_url(source_url)
    source = _parse_capture_source(capture_source, clean_url)
    provider = import_resolvers.classify_page(clean_url)
    # A direct-file URL is provenance only. This path stages explicit local bytes
    # and keeps the public-address rule on the separate URL download route.
    source_suffix = Path(urlsplit(clean_url).path).suffix.lower()
    direct_file = provider is None and (
        source_suffix == ".zip" or source_suffix in SUFFIX_TO_FILE_TYPE
    )
    if source is None and provider != "makerworld" and not direct_file:
        raise importer.ImportError_("makerworld_model_page_required")
    if source is not None and provider != source.provider:
        raise importer.ImportError_("capture_source_provider_url_mismatch")
    clean_name = Path(filename.replace("\\", "/")).name
    suffix = Path(clean_name).suffix.lower()
    if not clean_name:
        raise importer.ImportError_("filename_required")
    if suffix != ".zip" and suffix not in SUFFIX_TO_FILE_TYPE:
        raise importer.ImportError_("unsupported_file_type")
    if source is not None and source.provider == "thingiverse" and suffix == ".zip":
        raise importer.ImportError_("thingiverse_manual_file_required")

    row = InboxItem(
        owner_user_id=user.id,
        source_kind=InboxSourceKind.BROWSER,
        source_url=clean_url,
        source_identity_key=_publication_key(clean_url),
        source_hostname=urlsplit(clean_url).hostname,
        display_title=safe_item(title) if title else None,
        state=InboxItemState.RESOLVING,
    )
    session.add(row)
    session.flush()
    assert row.id is not None
    directory = settings.incoming_dir / "inbox" / str(row.id)
    directory.mkdir(parents=True, exist_ok=True)
    managed = directory / f"source{suffix}"
    try:
        digest = hashlib.sha256()
        size = storage.stream_to_path(
            stream, managed, max_bytes=settings.max_upload_bytes, digest=digest
        )
        if suffix == ".zip":
            entries = importer.inspect_archive(managed)
            legacy_manifest = {
                "kind": "archive",
                "title": safe_item(clean_name),
                "entries": [
                    {
                        "id": entry.name,
                        "name": entry.name,
                        "size": entry.size_bytes,
                        "file_type": entry.file_type,
                    }
                    for entry in entries
                    if entry.file_type
                ],
            }
        else:
            legacy_manifest = {
                "kind": "browser_file",
                "title": safe_item(clean_name),
                "filename": safe_item(clean_name),
                "size": size,
            }
        if source is not None:
            manifest = _local_capture_manifest(
                source, clean_name, size, suffix, entries if suffix == ".zip" else None
            )
        else:
            manifest = legacy_manifest
        row.manifest_json = json.dumps(manifest, separators=(",", ":"))
        row.staging_key = str(managed)
        row.display_title = row.display_title or legacy_manifest["title"]
        row.state = InboxItemState.REVIEW
        row.updated_at = utcnow()
        session.add(row)
        staging_leases.create_review_lease(
            session,
            inbox_item_id=row.id,
            owner_user_id=user.id,
            path=managed,
            size_bytes=size,
            sha256=digest.hexdigest(),
        )
        session.commit()
        session.refresh(row)
        record_capture_operation(
            source.provider if source is not None else "unknown",
            "browser_upload",
            "success",
            0.0,
            uploaded_bytes=size,
        )
        return row
    except Exception:
        session.rollback()
        managed.unlink(missing_ok=True)
        try:
            directory.rmdir()
        except OSError:
            pass
        raise


def _parse_capture_source(value: str | None, source_url: str) -> CaptureSource | None:
    """Validate the extension's bounded source object before staging any bytes."""
    if value is None:
        return None
    if len(value.encode("utf-8")) > MAX_MANIFEST_BYTES:
        raise importer.ImportError_("capture_source_too_large")
    try:
        raw = json.loads(value)
        if isinstance(raw, dict) and "tags" not in raw:
            # Legacy browser-upload payloads predate structured source tags.
            raw = {**raw, "tags": []}
        if isinstance(raw, dict):
            raw_provider = raw.get("provider")
            raw_item_id = raw.get("source_item_id")
            raw_url = raw.get("canonical_url")
            if (
                isinstance(raw_provider, str)
                and isinstance(raw_item_id, str)
                and isinstance(raw_url, str)
            ):
                try:
                    submitted = _canonical_capture_source_url(
                        raw_provider, source_url, raw_item_id
                    )
                    captured = _canonical_capture_source_url(
                        raw_provider, raw_url, raw_item_id
                    )
                except (KeyError, TypeError, ValueError, importer.ImportError_) as exc:
                    raise importer.ImportError_("capture_source_url_mismatch") from exc
                if submitted != captured:
                    raise importer.ImportError_("capture_source_url_mismatch")
        source = CaptureSource.from_dict(raw)
    except importer.ImportError_:
        raise
    except (TypeError, ValueError, CaptureContractError) as exc:
        raise importer.ImportError_("capture_source_invalid") from exc
    if source.provider not in {
        "makerworld",
        "printables",
        "thingiverse",
        "myminifactory",
        "cults",
        "thangs",
        "crealitycloud",
        "makeronline",
    }:
        raise importer.ImportError_("capture_source_provider_invalid")
    # CaptureSource deliberately removes query/fragment data.  Reject rather
    # than silently drop it at this trust boundary, especially signed URLs.
    if not isinstance(raw, dict) or not isinstance(raw.get("canonical_url"), str):
        raise importer.ImportError_("capture_source_url_not_canonical")
    try:
        submitted = _canonical_capture_source_url(
            source.provider, source_url, source.source_item_id
        )
        captured = _canonical_capture_source_url(
            source.provider, raw["canonical_url"], source.source_item_id
        )
    except (KeyError, TypeError) as exc:
        raise importer.ImportError_("capture_source_url_not_canonical") from exc
    if source.canonical_url not in {submitted, captured} or submitted != captured:
        raise importer.ImportError_("capture_source_url_mismatch")
    return source


def _local_capture_manifest(
    source: CaptureSource,
    filename: str,
    size: int,
    suffix: str,
    entries: list[Any] | None,
) -> dict[str, Any]:
    """Combine a trusted source draft with the files actually inspected locally."""
    if entries is None:
        files = [
            {"id": filename, "name": filename, "file_type": suffix[1:], "size": size}
        ]
    else:
        files = [
            {
                "id": entry.name,
                "name": entry.name,
                "file_type": entry.file_type,
                "size": entry.size_bytes,
            }
            for entry in entries
            if entry.file_type
        ]
    try:
        return CaptureManifestV2.from_dict(
            {
                "schema_version": 2,
                "kind": "model_files",
                "source": source.to_dict(),
                "files": files,
                "selected_ids": [item["id"] for item in files],
            }
        ).to_dict()
    except CaptureContractError as exc:
        raise importer.ImportError_("capture_manifest_invalid") from exc


def update(
    session: Session, user: User, row: InboxItem, payload: InboxItemUpdate
) -> InboxItem:
    if row.state in {
        InboxItemState.IMPORTING,
        InboxItemState.COMPLETED,
        InboxItemState.DISMISSED,
    }:
        raise OperationError("pending_import_not_editable", kind=ErrorKind.CONFLICT)
    resolved_selection: list[str] | None = None
    if payload.selected_ids is not None:
        resolved_selection = validate_import_selection(row, payload.selected_ids)
    if payload.title is not None:
        row.display_title = safe_item(payload.title)
    if "collection_id" in payload.model_fields_set:
        _require_target(session, user, payload.collection_id)
        row.target_collection_id = payload.collection_id
    if payload.tags is not None:
        row.requested_tags_json = json.dumps(payload.tags[:100])
    if resolved_selection is not None:
        manifest = _json_dict(row.manifest_json)
        # An empty V2 request means the manifest default (all files), as it
        # does at import time.  Persist that resolved selection instead of
        # serializing ``[]``, which the strict V2 contract rejects.
        manifest["selected_ids"] = resolved_selection[:500]
        row.manifest_json = json.dumps(manifest, separators=(",", ":"))
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _managed_staging(item_id: int, source: Path) -> Path:
    directory = settings.incoming_dir / "inbox" / str(item_id)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"source{source.suffix.lower()}"
    with source.open("rb") as incoming:
        storage.stream_to_path(incoming, target)
    try:
        source.unlink()
    except OSError:
        # The managed copy is complete and create-only. Preserve a duplicate
        # source rather than losing the durable staging reference.
        pass
    return target


def _begin_resolve(item_id: int) -> tuple[bool, str | None, int | None]:
    with get_session_factory().scoped_session() as session:
        row = session.get(InboxItem, item_id)
        # RESOLVING is accepted so an interrupted resolve Job resumes its own
        # work; the Job's active-subject claim keeps it the only resolver.
        if row is None or row.state not in {
            InboxItemState.CAPTURED,
            InboxItemState.FAILED,
            InboxItemState.RESOLVING,
        }:
            return False, None, None
        if (
            row.capture_request_key is not None
            or session.exec(
                select(CaptureUploadSlot.id)
                .where(CaptureUploadSlot.inbox_item_id == row.id)
                .limit(1)
            ).first()
            is not None
        ):
            return False, None, None
        row.state = InboxItemState.RESOLVING
        row.error_code = None
        row.retryable = False
        row.attempt_count += 1
        row.updated_at = utcnow()
        session.add(row)
        session.commit()
        return True, row.source_url, row.owner_user_id


def _finish_resolve(
    item_id: int, manifest: dict[str, Any], managed: Path | None
) -> None:
    with get_session_factory().scoped_session() as session:
        row = session.get(InboxItem, item_id)
        if row is None:
            _discard_resolve_staging(session, item_id, managed)
            session.commit()
            return

        title = manifest.get("title")
        source = manifest.get("source")
        if isinstance(source, dict):
            fields = source.get("fields")
            if isinstance(fields, dict) and isinstance(fields.get("title"), dict):
                title = fields["title"].get("value")

        values: dict[str, Any] = {
            "manifest_json": json.dumps(manifest, separators=(",", ":")),
            "display_title": row.display_title or title,
            "state": InboxItemState.REVIEW,
            "updated_at": utcnow(),
        }
        if manifest.get("kind") == "archive" and managed is not None:
            values["staging_key"] = str(managed)

        # Resolution runs outside the request transaction. The state predicate
        # prevents a stale resolver from resurrecting an item dismissed while
        # its network work was in flight.
        result = session.exec(
            sql_update(InboxItem)
            .where(
                col(InboxItem.id) == item_id,
                col(InboxItem.state) == InboxItemState.RESOLVING,
            )
            .values(**values)
        )
        if result.rowcount != 1:  # type: ignore[attr-defined]
            session.rollback()
            _discard_resolve_staging(session, item_id, managed)
            session.commit()
            return
        session.refresh(row)
        _finish_ready_capture(session, row)


def _discard_resolve_staging(
    session: Session, item_id: int, managed: Path | None
) -> None:
    """Release bytes produced by a resolver that lost its state race.

    A resolver normally owns no lease until review publication. If a caller
    supplied a lease for the exact managed path, use the lease's identity-aware
    cleanup instead of unlinking blindly; otherwise remove only the managed
    scratch file beneath the configured incoming root.
    """
    if managed is None:
        return
    lease = session.exec(
        select(StagingLease).where(
            StagingLease.inbox_item_id == item_id,
            StagingLease.path == str(managed),
        )
    ).first()
    if lease is not None:
        try:
            if not staging_leases.dismiss_review_lease(session, inbox_item_id=item_id):
                return
        except staging_leases.StagingLeaseError:
            # A concurrent ownership transfer keeps the lease as the durable
            # record of the bytes; never delete an object without its proof.
            return
    else:
        unlink_managed_file(managed, settings.incoming_dir)
    try:
        managed.parent.rmdir()
    except OSError:
        pass


def _fail_item(item_id: int, exc: Exception, fallback: str) -> None:
    with get_session_factory().scoped_session() as session:
        row = session.get(InboxItem, item_id)
        if row is not None:
            row.state = InboxItemState.FAILED
            row.error_code = safe_error(str(exc)) or fallback
            row.retryable = True
            row.updated_at = utcnow()
            session.add(row)
            session.commit()


def _prepare_archive(item_id: int, staged: Path, filename: str) -> tuple[dict, Path]:
    entries = importer.inspect_archive(staged)
    managed = _managed_staging(item_id, staged)
    return (
        {
            "kind": "archive",
            "title": safe_item(filename),
            "entries": [
                {
                    "id": entry.name,
                    "name": entry.name,
                    "size": entry.size_bytes,
                    "file_type": entry.file_type,
                }
                for entry in entries
                if entry.file_type
            ],
        },
        managed,
    )


async def resolve(
    item_id: int,
    *,
    owner: scratch_windows.WindowOwner | None = None,
    session_factory: SessionFactory | None = None,
) -> None:
    started, source_url, owner_user_id = await asyncio.to_thread(
        _begin_resolve, item_id
    )
    if not started:
        return

    managed: Path | None = None
    try:
        if not source_url:
            raise importer.ImportError_("url_required")
        if import_resolvers.classify_collection(source_url):
            resolved = await import_resolvers.resolve_collection_url(source_url)
            if not resolved:
                raise importer.ImportError_("collection_resolve_failed")
            title, members = resolved
            manifest = {
                "kind": "collection",
                "title": safe_item(title),
                "members": [
                    {
                        "id": member.source_id,
                        "title": safe_item(member.title),
                        "page_url": sanitize_source_url(member.page_url),
                    }
                    for member in members
                ],
            }
        else:
            capture = await import_resolvers.resolve_capture_manifest(source_url)
            if capture is None and owner_user_id is not None:
                capture = await import_resolvers.resolve_connected_provider_capture(
                    source_url,
                    import_resolvers.ProviderResolutionContext(
                        owner_user_id=owner_user_id,
                        session_factory=get_session_factory(),
                    ),
                )
            if capture is not None:
                manifest = capture.to_dict()
            else:
                listing = await import_resolvers.list_model_files(source_url)
                if listing is not None:
                    title, files = listing
                    manifest = {
                        "kind": "model_files",
                        "title": safe_item(title),
                        "files": [
                            {
                                "id": item.file_id,
                                "name": safe_item(item.name),
                                "file_type": item.file_type,
                                "size": item.size,
                            }
                            for item in files
                        ],
                    }
                else:
                    download_url = (
                        await import_resolvers.resolve_page_url(source_url)
                        or source_url
                    )
                    with scratch_windows.open_window(
                        kind=scratch_windows.WindowKind.DOWNLOAD,
                        max_bytes=settings.max_upload_bytes,
                        owner=owner,
                        session_factory=session_factory,
                    ) as window:
                        staged, filename = await importer.download_to_staging(
                            download_url,
                            window=window,
                            owner=owner,
                            session_factory=session_factory,
                        )
                        suffix = Path(filename).suffix.lower()
                        if suffix == ".zip" or (
                            zipfile.is_zipfile(staged) and suffix != ".3mf"
                        ):
                            manifest, managed = await asyncio.to_thread(
                                _prepare_archive, item_id, staged, filename
                            )
                        else:
                            size = staged.stat().st_size
                            staged.unlink(missing_ok=True)
                            managed = None
                            manifest = {
                                "kind": "direct",
                                "title": safe_item(filename),
                                "size": size,
                            }
        await asyncio.to_thread(_finish_resolve, item_id, manifest, managed)
    except Exception as exc:
        await asyncio.to_thread(_fail_item, item_id, exc, "resolve_failed")


def _copy_import_source(
    source: Path, target: Path, *, max_bytes: int | None = None
) -> str:
    """Copy a durable source into private staging while hashing its single read."""
    checkpoint(force=True)
    digest = hashlib.sha256()
    published = False
    try:
        with source.open("rb") as incoming:
            storage.stream_to_path(
                incoming,
                target,
                max_bytes=min(settings.max_upload_bytes, max_bytes)
                if max_bytes is not None
                else settings.max_upload_bytes,
                digest=digest,
                on_chunk=checkpoint,
            )
        published = True
        checkpoint(force=True)
        return digest.hexdigest()
    except BaseException:
        if published:
            importer.discard_staged_files([target])
        raise


def _zip_result_key(source_selection_id: str, entry_name: str) -> str:
    normalized = entry_name.replace("\\", "/").lstrip("/")
    raw = f"{source_selection_id}\x00{normalized}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def run_import_job(item_id: int, job_context: JobContext) -> None:
    """The ``ingestion.inbox_import`` step: rebuild the import from the item and run it.

    Everything is re-read from the Pending Import on every attempt, so a Job
    interrupted mid-import resumes it: files an earlier attempt committed are
    skipped by their ingestion keys.
    """
    job_id = job_context.job_id
    from app.modules.work.async_steps import run_async

    session_factory = get_session_factory()
    with session_factory.scoped_session() as session:
        row = session.get(InboxItem, item_id)
        if row is None or row.state != InboxItemState.IMPORTING or row.job_id != job_id:
            job_context.finish(JobOutcome.CANCELLED, error="pending_import_moved_on")
            return
        try:
            context = _import_context(session, row, job_id)
        except OperationError as exc:
            # ``_failed`` moves the item to FAILED with this code.
            logger.error("pending import %s has unreadable stored data", item_id)
            job_context.finish(JobOutcome.FAILED, error=exc.code, retryable=False)
            return
    run_async(_run_import(item_id, context, session_factory, job_context=job_context))


class _InboxBatchImport:
    """Consume a Pending Import's durable selections one disposable unit at a time."""

    def __init__(
        self,
        item_id: int,
        context: dict[str, Any],
        factory: SessionFactory,
        job: JobContext,
    ) -> None:
        self.item_id = item_id
        self.context = context
        self.factory = factory
        self.execution = JobExecution(job.job_id, job.attempt, job.execution_epoch)
        self.failure_code: str | None = None
        self._archive_assets: dict[str, ResolvedAsset] = {}
        self.batch = importer.begin_batch(
            job_context=job,
            collection=context["collection_path"],
            tags=context["tags"],
            source_url=context["source_url"],
            actor_user_id=context["owner_id"],
            session_factory=factory,
            inbox_item_id=item_id,
        )
        self.batch.begin(None)

    def _acknowledge(
        self, record: EntryRecord, selection: str | None, result_key: str | None
    ) -> None:
        if selection is None or result_key is None:
            return
        item: dict[str, object] = {
            "name": record.spec.display_name,
            "source_selection_id": selection,
            "result_key": result_key,
        }
        if record.published:
            item.update(
                model_id=record.model_id,
                file_id=record.file_id,
                deduplicated=record.state is IngestionEntryState.DEDUPLICATED,
            )
        else:
            item["error"] = record.error_code
        with self.factory.scoped_session() as session:
            current = registry.lock_execution(
                session,
                self.execution.job_id,
                epoch=self.execution.execution_epoch,
                attempt=self.execution.attempt,
                states=(JobState.RUNNING,),
            )
            row = session.exec(
                select(InboxItem).where(InboxItem.id == self.item_id).with_for_update()
            ).first()
            if (
                current is None
                or row is None
                or row.job_id != self.execution.job_id
                or row.state is not InboxItemState.IMPORTING
            ):
                raise OperationCancelled()
            durable, _, _ = _record_v2_results(session, row, {"items": [item]})
            if record.published and not durable:
                raise RuntimeError("provenance_link_missing")
            session.commit()

    @contextmanager
    def source(
        self, spec: EntrySpec, resolved: ResolvedAsset | None = None
    ) -> Iterator[None]:
        """Isolate a source failure; cancellation remains outside Exception."""
        try:
            yield
        except importer.WindowReleaseError, scratch_windows.WindowCleanupError:
            raise
        except Exception as exc:
            records = self.batch.source_entries(spec.descriptor.source_id)
            expanded = any(
                isinstance(record.spec.descriptor, ArchiveSource) for record in records
            )
            pending = [
                record.spec
                for record in records
                if not record.published
                and (not expanded or isinstance(record.spec.descriptor, ArchiveSource))
            ]
            if records and not pending:
                raise
            reason = importer.import_failure_code(exc)
            if self.failure_code is None:
                self.failure_code = reason
            for failed in pending or [spec]:
                asset = self._archive_assets.get(failed.display_name, resolved)
                key = (
                    _zip_result_key(asset.source_selection_id, failed.display_name)
                    if asset is not None
                    and isinstance(failed.descriptor, ArchiveSource)
                    else "self"
                )
                self.batch.decorate(
                    failed,
                    source_selection_id=asset.source_selection_id if asset else None,
                    result_key=key if asset else None,
                )
                record = self.batch.record_failure(failed, reason)
                self._acknowledge(
                    record, asset.source_selection_id if asset else None, key
                )

    def _retire_expansion_placeholder(
        self, source_id: str, resolved: ResolvedAsset | None
    ) -> None:
        """An expanded selection supersedes only its failed pre-download result."""
        placeholders = [
            record
            for record in self.batch.source_entries(source_id)
            if not isinstance(record.spec.descriptor, ArchiveSource)
            and not record.published
        ]
        if not placeholders:
            return
        if resolved is not None:
            with self.factory.scoped_session() as session:
                current = registry.lock_execution(
                    session,
                    self.execution.job_id,
                    epoch=self.execution.execution_epoch,
                    attempt=self.execution.attempt,
                    states=(JobState.RUNNING,),
                )
                row = session.exec(
                    select(InboxItem)
                    .where(InboxItem.id == self.item_id)
                    .with_for_update()
                ).first()
                if (
                    current is None
                    or row is None
                    or row.job_id != self.execution.job_id
                    or row.state is not InboxItemState.IMPORTING
                ):
                    raise OperationCancelled()
                previous = session.exec(
                    select(InboxItemResult).where(
                        InboxItemResult.inbox_item_id == self.item_id,
                        InboxItemResult.source_selection_id
                        == resolved.source_selection_id,
                        InboxItemResult.result_key == "self",
                    )
                ).first()
                if previous is not None and previous.model_id is None:
                    session.delete(previous)
                session.commit()
        for record in placeholders:
            self.batch.supersede(record.spec)

    def confirmed(
        self,
        spec: EntrySpec,
        resolved: ResolvedAsset | None = None,
        result_key: str = "self",
    ) -> bool:
        selection = resolved.source_selection_id if resolved is not None else None
        self.batch.decorate(
            spec,
            source_selection_id=selection,
            result_key=result_key if selection is not None else None,
        )
        self.batch.register((spec,))
        record = self.batch.confirmed(spec)
        if record is None:
            return False
        self._acknowledge(record, selection, result_key)
        return True

    def confirmed_source(
        self, source_id: str, resolved: ResolvedAsset | None = None
    ) -> bool:
        records = self.batch.source_entries(source_id)
        if not records:
            return False
        reused = [
            self.confirmed(
                record.spec,
                resolved,
                _zip_result_key(resolved.source_selection_id, record.spec.display_name)
                if resolved is not None
                and isinstance(record.spec.descriptor, ArchiveSource)
                else "self",
            )
            for record in records
        ]
        return all(reused)

    def consume(
        self,
        spec: EntrySpec,
        staged: tuple[Path, str] | StagedArchiveEntry,
        resolved: ResolvedAsset | None = None,
        result_key: str = "self",
        container_entry: str | None = None,
        digest: str | None = None,
    ) -> None:
        path = staged.path if isinstance(staged, StagedArchiveEntry) else staged[0]
        try:
            value: StagedInput = staged
            if isinstance(staged, StagedArchiveEntry):
                digest = staged.received_sha256()
            if resolved is not None:
                value = StagedAsset(
                    resolved=resolved,
                    staged_path=path,
                    result_key=result_key,
                    blob_sha256=digest
                    if digest is not None
                    else sha256_file(path, on_chunk=checkpoint),
                    container_entry_path=container_entry,
                )
            record = self.batch.consume(spec, value)
            self._acknowledge(
                record, resolved.source_selection_id if resolved else None, result_key
            )
        finally:
            importer.discard_staged_files(
                (path,), strict=True, session_factory=self.factory
            )

    def _authority(self) -> None:
        checkpoint(force=True)
        with self.factory.scoped_session() as session:
            self._lock_source_authority(session)

    def _lock_source_authority(self, session: Session) -> None:
        job = registry.lock_execution(
            session,
            self.execution.job_id,
            epoch=self.execution.execution_epoch,
            attempt=self.execution.attempt,
            states=(JobState.RUNNING,),
        )
        row = session.exec(
            select(InboxItem).where(InboxItem.id == self.item_id).with_for_update()
        ).first()
        if (
            job is None
            or row is None
            or row.job_id != self.execution.job_id
            or row.state != InboxItemState.IMPORTING
        ):
            raise OperationCancelled()

    @contextmanager
    def _source_custody(self, source: Path) -> Iterator[Path]:
        with self.factory.scoped_session() as session:
            self._lock_source_authority(session)
            try:
                holder = staging_leases.open_leased_input(
                    session,
                    job_id=self.execution.job_id,
                    path=source,
                    checkpoint=self._authority,
                )
            except staging_leases.StagingLeaseNotFoundError:
                holder = None
        if holder is None:
            yield source
        else:
            with holder as owned:
                yield owned

    def slot_copy(
        self, file_id: str, key: str, spec: EntrySpec, resolved: ResolvedAsset
    ) -> None:
        scratch_windows.recover_prior_windows(
            scratch_windows.JobWindowOwner(
                self.execution.job_id, self.execution.execution_epoch
            ),
            self.factory,
        )
        with self.factory.scoped_session() as session:
            slot = session.exec(
                select(CaptureUploadSlot).where(
                    CaptureUploadSlot.inbox_item_id == self.item_id,
                    CaptureUploadSlot.source_file_id == file_id,
                )
            ).one()
            slot_id, size, receipt = slot.id, slot.size_bytes, slot.receipt_json
        with scratch_windows.open_window(
            kind=scratch_windows.WindowKind.LOCAL_COPY,
            max_bytes=max(1, size),
            owner=scratch_windows.RequestWindowOwner(uuid.uuid4().hex),
            session_factory=self.factory,
        ) as window:
            with self.factory.scoped_session() as session:
                self._lock_source_authority(session)
                slot = session.get(CaptureUploadSlot, slot_id)
                lease = session.exec(
                    select(StagingLease).where(
                        StagingLease.capture_upload_slot_origin_id == slot_id,
                        StagingLease.job_id == self.execution.job_id,
                    )
                ).first()
                if (
                    slot is None
                    or slot.inbox_item_id != self.item_id
                    or slot.source_file_id != file_id
                    or slot.storage_key != key
                    or slot.state != CaptureUploadSlotState.UPLOADED
                    or slot.size_bytes != size
                    or slot.receipt_json != receipt
                    or lease is None
                    or lease.receipt_json != receipt
                ):
                    raise importer.ImportError_("capture_upload_slots_incomplete")
                window.claim_job(
                    session,
                    scratch_windows.JobWindowOwner(
                        self.execution.job_id,
                        self.execution.execution_epoch,
                    ),
                )
                session.commit()
            self._authority()
            backend = get_backend()
            source = backend.direct_path(key)
            if source is not None:
                self._copy_in_window(source, spec, resolved, window, size)
            else:
                limit = settings.ingestion_batch_max_mb * 1024 * 1024
                if size > limit:
                    raise importer.ImportError_("batch_entry_too_large")
                target = window.directory / (
                    "artifact" + Path(spec.display_name).suffix
                )
                digest = hashlib.sha256()
                received = 0
                with ExitStack() as stream_scope, target.open("xb") as output:
                    chunks = backend.stream_chunks(key)
                    close = getattr(chunks, "close", None)
                    if callable(close):
                        stream_scope.callback(close)
                    for chunk in chunks:
                        checkpoint(force=True)
                        received += len(chunk)
                        if received > min(size, limit):
                            raise importer.ImportError_("batch_entry_too_large")
                        output.write(chunk)
                        digest.update(chunk)
                if received != size:
                    raise importer.ImportError_("batch_snapshot_mismatch")
                window.seal(target)
                self._consume_materialized(target, spec, resolved, digest.hexdigest())

    def _consume_materialized(
        self,
        source: Path,
        spec: EntrySpec,
        resolved: ResolvedAsset | None,
        digest: str,
    ) -> None:
        if Path(spec.display_name).suffix.lower() == ".zip":
            names = [
                entry.name
                for entry in importer.inspect_archive(source)
                if entry.file_type
            ]
            self.archive(source, names, spec.descriptor.source_id, resolved)
        else:
            self.consume(spec, (source, spec.display_name), resolved, digest=digest)

    def archive(
        self,
        source: Path,
        wanted: list[str],
        source_id: str,
        resolved: ResolvedAsset | None = None,
        manifest: CaptureManifest | None = None,
    ) -> None:
        with self._source_custody(source):
            captured = {}
            if manifest is not None:
                for file in manifest.files:
                    asset = _local_resolved_asset(manifest, file.id, file=file)
                    captured[file.id] = asset
                    captured[file.name] = asset
                self._archive_assets = captured

            def capture(spec: EntrySpec) -> tuple[ResolvedAsset | None, str]:
                if resolved is not None:
                    return resolved, _zip_result_key(
                        resolved.source_selection_id, spec.display_name
                    )
                if manifest is not None:
                    asset = captured.get(spec.display_name)
                    if asset is None:
                        raise importer.ImportError_("capture_manifest_invalid")
                    return asset, _zip_result_key(
                        asset.source_selection_id, spec.display_name
                    )
                return None, "self"

            wanted_names = set(wanted)
            retained = [
                record.spec
                for record in self.batch.source_entries(source_id)
                if isinstance(record.spec.descriptor, ArchiveSource)
                and (
                    not wanted_names
                    or record.spec.display_name in wanted_names
                    or record.spec.descriptor.entry_id in wanted_names
                )
            ]
            if retained:
                reused = [self.confirmed(spec, *capture(spec)) for spec in retained]
                if all(reused):
                    return
            specs = importer.archive_entry_specs(source, wanted, source_id)
            if retained and set(specs) != set(retained):
                raise importer.ImportError_("batch_snapshot_mismatch")
            self.batch.register(specs)
            self._retire_expansion_placeholder(source_id, resolved)
            by_name = {spec.display_name: spec for spec in specs}

            def skip(entry) -> bool:
                spec = by_name[entry.name.replace("\\", "/")]
                return self.confirmed(spec, *capture(spec))

            with closing(
                importer.iter_archive_entries(
                    source,
                    wanted,
                    skip_entry=skip,
                    owner=scratch_windows.JobWindowOwner(
                        self.execution.job_id, self.execution.execution_epoch
                    ),
                    session_factory=self.factory,
                )
            ) as entries:
                for entry, staged in entries:
                    spec = by_name[entry.name.replace("\\", "/")]
                    asset, result_key = capture(spec)
                    self.consume(
                        spec,
                        staged,
                        asset,
                        result_key,
                        spec.display_name if asset else None,
                    )

    def copy(
        self, source: Path, spec: EntrySpec, resolved: ResolvedAsset | None = None
    ) -> None:
        if self.confirmed(spec, resolved):
            return
        with self._source_custody(source):
            size = source.stat().st_size
            with scratch_windows.open_window(
                kind=scratch_windows.WindowKind.LOCAL_COPY,
                max_bytes=max(1, size),
                owner=scratch_windows.JobWindowOwner(
                    self.execution.job_id, self.execution.execution_epoch
                ),
                session_factory=self.factory,
            ) as window:
                self._copy_in_window(source, spec, resolved, window, size)

    def _copy_in_window(
        self,
        source: Path,
        spec: EntrySpec,
        resolved: ResolvedAsset | None,
        window: scratch_windows.ScratchWindow,
        size: int,
    ) -> None:
        limit = settings.ingestion_batch_max_mb * 1024 * 1024
        if size > limit:
            raise importer.ImportError_("batch_entry_too_large")
        if source.stat().st_size != size:
            raise importer.ImportError_("batch_snapshot_mismatch")
        target = window.directory / ("artifact" + Path(spec.display_name).suffix)
        digest = _copy_import_source(source, target, max_bytes=min(size, limit))
        if target.stat().st_size != size:
            raise importer.ImportError_("batch_snapshot_mismatch")
        window.seal(target)
        self._consume_materialized(target, spec, resolved, digest)

    async def remote(
        self,
        source_id: str,
        selection: str,
        filename: str,
        url: str,
        resolved: ResolvedAsset | None = None,
    ) -> None:
        spec = importer.direct_entry_spec(source_id, selection, filename)
        retained = self.batch.source_entries(source_id)
        children = [
            record.spec
            for record in retained
            if isinstance(record.spec.descriptor, ArchiveSource)
        ]
        if children:
            reused = [
                self.confirmed(
                    child,
                    resolved,
                    _zip_result_key(selection, child.display_name)
                    if resolved
                    else "self",
                )
                for child in children
            ]
            if all(reused):
                return
        elif any(record.key == spec.key for record in retained):
            if self.confirmed(spec, resolved):
                return
        # The accepted manifest is the source intent. A response of unknown
        # container kind becomes either one unit or frozen archive children.
        with scratch_windows.open_window(
            kind=scratch_windows.WindowKind.DOWNLOAD,
            max_bytes=settings.ingestion_batch_max_mb * 1024 * 1024,
            owner=scratch_windows.JobWindowOwner(
                self.execution.job_id, self.execution.execution_epoch
            ),
            session_factory=self.factory,
        ) as window:
            staged, actual_name = await importer.download_to_staging(
                url,
                window_max_bytes=window.max_bytes,
                window=window,
            )
            checkpoint(force=True)
            suffix = Path(actual_name).suffix.lower()
            if suffix == ".zip" or (zipfile.is_zipfile(staged) and suffix != ".3mf"):
                names = [
                    entry.name
                    for entry in importer.inspect_archive(staged)
                    if entry.file_type
                ]
                self.archive(staged, names, source_id, resolved)
            else:
                self.batch.register((spec,))
                self.batch.decorate(
                    spec,
                    source_selection_id=selection if resolved else None,
                    result_key="self" if resolved else None,
                )
                self.consume(spec, (staged, actual_name), resolved)


def _source_identity(source: str, selection: str) -> str:
    return json.dumps([source, selection], separators=(",", ":"))


def _local_resolved_asset(
    manifest: CaptureManifest, file_id: str, *, file: CaptureFile | None = None
) -> ResolvedAsset:
    if file is None:
        file = next(file for file in manifest.files if file.id == file_id)
    return ResolvedAsset(
        manifest=manifest,
        source_selection_id=file.id,
        source_file_id=file.id,
        source_filename=file.name,
        download_url=manifest.source.canonical_url,
        source_item_id=manifest.source.source_item_id or manifest.source.canonical_url,
    )


async def _run_import(
    item_id: int,
    context: dict[str, Any],
    session_factory: SessionFactory,
    *,
    job_context: JobContext,
) -> None:
    manifest = context["manifest"]
    selected = context["selected"]
    source_url = context["source_url"]
    staging_key = context["staging_key"]
    try:
        checkpoint(force=True)
        flow = _InboxBatchImport(item_id, context, session_factory, job_context)
        v2 = None
        if manifest.get("schema_version") in (2, 3):
            try:
                v2 = parse_capture_manifest(manifest)
            except ValueError as exc:
                raise importer.ImportError_("capture_manifest_invalid") from exc
        kind = manifest.get("kind")
        if v2 is not None and context.get("slot_storage"):
            files = {file.id: file for file in v2.files}
            wanted = [file_id for file_id in selected if file_id in files] or list(
                files
            )
            for file_id in wanted:
                checkpoint(force=True)
                resolved = _local_resolved_asset(v2, file_id, file=files[file_id])
                spec = importer.direct_entry_spec(
                    _source_identity(source_url, file_id),
                    file_id,
                    files[file_id].name,
                    size_bytes=files[file_id].size,
                )
                if flow.confirmed(spec, resolved):
                    continue
                with flow.source(spec, resolved):
                    key = context["slot_storage"].get(file_id)
                    if key is None:
                        raise importer.ImportError_("capture_upload_slots_incomplete")
                    flow.slot_copy(file_id, key, spec, resolved)
        elif v2 is not None and staging_key:
            source = Path(staging_key)
            files = {file.id: file for file in v2.files}
            wanted = [file_id for file_id in selected if file_id in files] or list(
                files
            )
            if source.suffix.lower() == ".zip":
                resolved = _local_resolved_asset(v2, wanted[0], file=files[wanted[0]])
                spec = importer.direct_entry_spec(
                    source_url, wanted[0], files[wanted[0]].name
                )
                with flow.source(spec, resolved):
                    flow.archive(
                        source,
                        [files[file_id].name for file_id in wanted],
                        source_url,
                        manifest=v2,
                    )
            else:
                resolved = _local_resolved_asset(v2, wanted[0])
                spec = importer.direct_entry_spec(
                    source_url, resolved.source_selection_id, resolved.source_filename
                )
                with flow.source(spec, resolved):
                    flow.copy(source, spec, resolved)
        elif kind == "archive":
            if not staging_key:
                raise importer.ImportError_("staging_expired")
            entries = [entry["id"] for entry in manifest.get("entries", [])]
            wanted = [entry for entry in selected if entry in entries] or entries
            spec = importer.direct_entry_spec(
                source_url, source_url, Path(staging_key).name
            )
            with flow.source(spec):
                flow.archive(Path(staging_key), wanted, source_url)
        elif kind == "browser_file":
            filename = manifest.get("filename")
            if not staging_key or not isinstance(filename, str):
                raise importer.ImportError_("staging_expired")
            spec = importer.direct_entry_spec(source_url, filename, filename)
            with flow.source(spec):
                flow.copy(Path(staging_key), spec)
        elif kind == "model_files":
            if v2 is not None:
                wanted = selected or list(v2.selected_ids)
                files = {file.id: file for file in v2.files}
                unfinished = []
                for file_id in wanted:
                    resolved = _local_resolved_asset(v2, file_id, file=files[file_id])
                    source_id = _source_identity(resolved.source_item_id, file_id)
                    retained = flow.batch.source_entries(source_id)
                    children = [
                        record.spec
                        for record in retained
                        if isinstance(record.spec.descriptor, ArchiveSource)
                    ]
                    if children:
                        reused = [
                            flow.confirmed(
                                spec,
                                resolved,
                                _zip_result_key(file_id, spec.display_name),
                            )
                            for spec in children
                        ]
                        if all(reused):
                            continue
                    else:
                        spec = importer.direct_entry_spec(
                            source_id, file_id, files[file_id].name
                        )
                        if any(
                            record.key == spec.key for record in retained
                        ) and flow.confirmed(spec, resolved):
                            continue
                    unfinished.append(file_id)
                resolved_assets = (
                    await import_resolvers.resolve_selected_assets(
                        source_url,
                        v2,
                        unfinished,
                        import_resolvers.ProviderResolutionContext(
                            owner_user_id=context["owner_id"],
                            session_factory=session_factory,
                        ),
                    )
                    if unfinished
                    else []
                )
                for resolved in resolved_assets:
                    checkpoint(force=True)
                    spec = importer.direct_entry_spec(
                        _source_identity(
                            resolved.source_item_id, resolved.source_selection_id
                        ),
                        resolved.source_selection_id,
                        resolved.source_filename,
                    )
                    with flow.source(spec, resolved):
                        await flow.remote(
                            _source_identity(
                                resolved.source_item_id, resolved.source_selection_id
                            ),
                            resolved.source_selection_id,
                            resolved.source_filename,
                            resolved.download_url,
                            resolved,
                        )
            else:
                files = {file["id"]: file for file in manifest.get("files", [])}
                wanted = [file_id for file_id in selected if file_id in files] or list(
                    files
                )
                chosen = [
                    import_resolvers.ModelFile(
                        file_id=file_id,
                        name=files[file_id]["name"],
                        file_type=files[file_id]["file_type"],
                        size=files[file_id].get("size"),
                    )
                    for file_id in wanted
                ]
                bundle_id = json.dumps(
                    ["selection", source_url, sorted(file.file_id for file in chosen)],
                    separators=(",", ":"),
                )
                if not flow.confirmed_source(bundle_id):
                    unfinished = [
                        file
                        for file in chosen
                        if not flow.confirmed_source(
                            _source_identity(source_url, file.file_id)
                        )
                    ]
                    downloads = (
                        await import_resolvers.resolve_selected_sources(
                            source_url, unfinished
                        )
                        if unfinished
                        else ()
                    )
                    for download in downloads:
                        checkpoint(force=True)
                        if isinstance(download, import_resolvers.SelectedFileDownload):
                            file = download.file
                            spec = importer.direct_entry_spec(
                                _source_identity(source_url, file.file_id),
                                file.file_id,
                                file.name,
                            )
                            with flow.source(spec):
                                await flow.remote(
                                    _source_identity(source_url, file.file_id),
                                    file.file_id,
                                    file.name,
                                    download.url,
                                )
                        else:
                            spec = importer.direct_entry_spec(
                                bundle_id, bundle_id, "selection.zip"
                            )
                            with flow.source(spec):
                                await flow.remote(
                                    bundle_id, bundle_id, "selection.zip", download.url
                                )
        elif kind == "collection":
            members = {member["id"]: member for member in manifest.get("members", [])}
            wanted = [
                member_id for member_id in selected if member_id in members
            ] or list(members)
            for member_id in wanted:
                checkpoint(force=True)
                member_url = members[member_id]["page_url"]
                if flow.confirmed_source(member_url):
                    continue
                spec = importer.direct_entry_spec(
                    member_url, member_id, members[member_id].get("title") or member_id
                )
                with flow.source(spec):
                    link = (
                        await import_resolvers.resolve_page_url(member_url)
                        or member_url
                    )
                    await flow.remote(
                        member_url,
                        member_id,
                        spec.display_name,
                        link,
                    )
        else:
            if not flow.confirmed_source(source_url):
                spec = importer.direct_entry_spec(
                    source_url,
                    source_url,
                    manifest.get("title")
                    or Path(urlsplit(source_url).path).name
                    or "download",
                )
                with flow.source(spec):
                    link = (
                        await import_resolvers.resolve_page_url(source_url)
                        or source_url
                    )
                    await flow.remote(
                        source_url,
                        source_url,
                        spec.display_name,
                        link,
                    )
        flow.batch.discovery_complete()
        flow.batch.finish(failure_code=flow.failure_code)
        checkpoint(force=True)
        _finish_import(item_id, flow.execution, session_factory)
    except Exception as exc:
        job_context.finish(JobOutcome.FAILED, error=failure_of(exc), retryable=True)
        _fail_import(item_id, exc, session_factory, job_context)


def begin_ready_import(session: Session, row: InboxItem) -> None:
    """Validate a saved capture and queue it without asking for the choices again."""
    manifest = _json_dict(row.manifest_json)
    kind = manifest.get("kind")
    names = (
        [manifest.get("title")]
        if kind == "direct"
        else [
            entry.get("name")
            for entry in manifest.get("files", [])
            if isinstance(entry, dict)
        ]
        if kind == "model_files"
        else [manifest.get("filename")]
        if kind == "browser_file"
        else []
    )
    if row.review_reason is None:
        if (
            manifest.get("warnings")
            or not names
            or any(
                not isinstance(name, str)
                or Path(name).suffix.lower() not in SUFFIX_TO_FILE_TYPE
                for name in names
            )
        ):
            row.review_reason = InboxReviewReason.FILES_NEED_REVIEW
        else:
            owner = session.get(User, row.owner_user_id)
            if owner is None:
                raise OperationError(
                    "pending_import_owner_missing", kind=ErrorKind.GONE
                )
            try:
                with session.begin_nested():
                    _require_target(session, owner, row.target_collection_id)
                    if row.target_collection_id is None:
                        assert row.id is not None
                        name = (row.display_title or f"Import {row.id}").replace(
                            "/", " "
                        )
                        collection = (
                            taxonomy.resolve_or_create_collection_in_transaction(
                                session, name
                            )
                        )
                        if collection is None:
                            raise OperationError("invalid_collection_name")
                        row.target_collection_id = collection.id
            except OperationError, IntegrityError:
                row.review_reason = InboxReviewReason.DESTINATION_NOT_EDITABLE
            else:
                begin_import(session, row, [], notify=True)
                return
    session.add(row)
    session.commit()


def _finish_ready_capture(session: Session, row: InboxItem) -> None:
    if row.on_ready == InboxImportIntent.IMPORT:
        begin_ready_import(session, row)
    else:
        session.add(row)
        session.commit()


def begin_import(
    session: Session, row: InboxItem, selected_ids: list[str], *, notify: bool = False
) -> str | None:
    """Accept an import: REVIEW becomes IMPORTING under a new queued Job.

    Records the selection on the item, the Job, and (for a browser capture)
    the transfer of its staged bytes to the Job, in one commit. The caller
    nudges ``ingestion.inbox_import``. ``None`` when the item's staged bytes have
    expired: the item is failed instead, since an import without durable
    ownership of its bytes must not be dispatched.
    """
    if row.state != InboxItemState.REVIEW:
        raise OperationError("pending_import_not_ready", kind=ErrorKind.CONFLICT)
    assert row.id is not None
    user = session.get(User, row.owner_user_id)
    if user is None:
        raise OperationError("pending_import_owner_missing", kind=ErrorKind.GONE)
    _require_target(session, user, row.target_collection_id)
    selected = validate_import_selection(row, selected_ids)
    manifest = _json_dict(row.manifest_json)
    manifest["selected_ids"] = selected
    row.manifest_json = json.dumps(manifest, separators=(",", ":"))
    row.state = InboxItemState.IMPORTING
    row.error_code = None
    row.review_reason = None
    row.retryable = False
    row.updated_at = utcnow()
    job_id = work_service.request(
        session,
        definition=JobKind.INGESTION_INBOX_IMPORT,
        subject_key=f"inbox_item/{row.id}",
        owner_user_id=row.owner_user_id,
    )
    row.job_id = job_id
    if row.source_kind == InboxSourceKind.BROWSER and manifest.get("kind") != "direct":
        try:
            has_slots = (
                session.exec(
                    select(CaptureUploadSlot).where(
                        CaptureUploadSlot.inbox_item_id == row.id
                    )
                ).first()
                is not None
            )
            if has_slots:
                staging_leases.transfer_capture_slots_to_job(
                    session, inbox_item_id=row.id, job_id=job_id
                )
            else:
                staging_leases.transfer_inbox_to_job(
                    session, inbox_item_id=row.id, job_id=job_id
                )
        except staging_leases.StagingLeaseError:
            session.rollback()
            item_id = row.id
            fresh = session.get(InboxItem, item_id)
            if fresh is None:
                return None
            fresh.state = InboxItemState.FAILED
            fresh.error_code = "staging_expired"
            fresh.retryable = False
            fresh.job_id = None
            session.add(fresh)
            session.commit()
            return None
    session.add(row)
    if notify:
        nudge_after_commit(session, JobKind.INGESTION_INBOX_IMPORT)
    session.commit()
    return job_id


def _import_context(session: Session, row: InboxItem, job_id: str) -> dict[str, Any]:
    collection = (
        session.get(Collection, row.target_collection_id)
        if row.target_collection_id
        else None
    )
    manifest = _json_dict(row.manifest_json)
    return {
        "manifest": manifest,
        "selected": selected_ids(row.manifest_json),
        "source_url": row.source_url,
        "staging_key": row.staging_key,
        "job_id": job_id,
        "collection_path": collection.path if collection else None,
        "tags": ",".join(requested_tags(row.requested_tags_json)) or None,
        "owner_id": row.owner_user_id,
        "slot_storage": {
            slot.source_file_id: slot.storage_key
            for slot in session.exec(
                select(CaptureUploadSlot).where(
                    CaptureUploadSlot.inbox_item_id == row.id
                )
            ).all()
            if slot.role == "file" and slot.source_file_id and slot.storage_key
        },
    }


def _lock_import_completion(
    session: Session, item_id: int, execution: JobExecution
) -> bool:
    job = registry.lock_execution(
        session,
        execution.job_id,
        epoch=execution.execution_epoch,
        attempt=execution.attempt,
        states=TERMINAL_STATES,
    )
    if job is None:
        return False
    return (
        session.exec(
            select(InboxItem.job_id).where(InboxItem.id == item_id).with_for_update()
        ).first()
        == execution.job_id
    )


def _finish_import(
    item_id: int, execution: JobExecution, session_factory: SessionFactory
) -> None:
    job = registry.get(execution.job_id)
    with session_factory.scoped_session() as session:
        row = session.get(InboxItem, item_id)
        if row is None:
            return
        cover_writes: list[source_covers.SourceCoverCandidate] = []
        stale_images: list[source_covers.StaleSourceImage] = []
        # The cover intent uses a separate engine-bound transaction. Keep this
        # terminalization session in ``no_autoflush`` until that intent commit
        # is complete; otherwise result upserts or Inbox state assignment can
        # open a SQLite write transaction and contend with the intent writer.
        with session.no_autoflush:
            results_durable, succeeded, failed = _record_v2_results(
                session, row, job.result if job is not None else None
            )
            if job is not None:
                # Legacy selections have durable batch outcomes but no V2 result rows.
                failed = max(failed, job.failed)
            if job and job.state == "completed" and job.model_id and results_durable:
                row.state = InboxItemState.COMPLETED
                row.resulting_model_id = job.model_id
                row.completed_at = utcnow()
                row.completion = (
                    InboxItemCompletion.PARTIAL
                    if failed
                    else InboxItemCompletion.COMPLETE
                )
                row.retryable = failed > 0
                if not row.retryable:
                    # Result upserts have not flushed: include both new receipts
                    # and previously committed results from selective retries.
                    results = list(
                        session.exec(
                            select(InboxItemResult).where(
                                InboxItemResult.inbox_item_id == item_id
                            )
                        ).all()
                    )
                    results.extend(
                        result
                        for result in session.new
                        if isinstance(result, InboxItemResult)
                        and result.inbox_item_id == item_id
                    )
                    model_ids = {
                        result.model_id
                        for result in results
                        if result.model_id is not None
                        and result.state
                        in {
                            InboxItemResultState.IMPORTED,
                            InboxItemResultState.DEDUPLICATED,
                        }
                    }
                    model_ids.add(job.model_id)
                    for model_id in sorted(model_ids):
                        cover_result = _attach_capture_cover(
                            session,
                            row.model_copy(update={"resulting_model_id": model_id}),
                        )
                        if cover_result is False:
                            row.error_code = "capture_cover_attach_pending"
                            row.retryable = True
                        elif isinstance(
                            cover_result, source_covers.SourceCoverCandidate
                        ):
                            cover_writes.append(cover_result)
                    positions = session.exec(
                        select(CaptureUploadSlot.image_position)
                        .where(
                            CaptureUploadSlot.inbox_item_id == item_id,
                            CaptureUploadSlot.role == "cover",
                            CaptureUploadSlot.image_position > 0,
                        )
                        .order_by(CaptureUploadSlot.image_position)
                    ).all()
                    for position in positions:
                        assert position is not None
                        for model_id in sorted(model_ids):
                            image_result = _attach_capture_cover(
                                session,
                                row.model_copy(update={"resulting_model_id": model_id}),
                                position=position,
                            )
                            if image_result is False:
                                row.error_code = "capture_cover_attach_pending"
                                row.retryable = True
                            elif isinstance(
                                image_result, source_covers.SourceCoverCandidate
                            ):
                                cover_writes.append(image_result)
                    if not row.retryable:
                        stale_images = _prepare_stale_gallery(session, cover_writes)
                # Byte publication above precedes the short authority transaction.
                # Never clean staging or commit completion across a retry.
                if not _lock_import_completion(session, item_id, execution):
                    # The private candidate has a durable PENDING receipt and
                    # no visible cover pointer. Orphan recovery can retire it;
                    # this stale execution cannot publish or remove any cover.
                    session.rollback()
                    return
                # Local staging is removed before source/cover locks or any
                # storage anchor. Candidate preparation never touched it.
                if row.staging_key and not row.retryable:
                    if _release_inbox_staging(session, row):
                        row.staging_key = None
                    else:
                        row.error_code = "capture_upload_cleanup_pending"
                        row.retryable = True
                for cover_write in cover_writes:
                    source_covers.attach_candidate(session, cover_write)
                for stale in stale_images:
                    source_covers.detach_stale_image(session, stale)
                if not row.retryable and not _cleanup_capture_slots(
                    session,
                    row,
                    durable_only=True,
                    cover_candidates=tuple(cover_writes),
                ):
                    row.error_code = "capture_upload_cleanup_pending"
                    row.retryable = True
            else:
                if not _lock_import_completion(session, item_id, execution):
                    session.rollback()
                    return
                row.state = InboxItemState.FAILED
                row.error_code = (
                    job.error
                    if job and job.error
                    else "provenance_link_missing"
                    if not results_durable
                    else "import_failed"
                )
                row.retryable = True
            row.updated_at = utcnow()
            session.add(row)
        try:
            session.flush()
            for cover_write in cover_writes:
                source_covers.adopt_candidate(session, cover_write)
            for stale in stale_images:
                source_covers.retire_stale_image(session, stale)
            session.commit()
        except Exception:
            session.rollback()
            for cover_write in cover_writes:
                abandon_publication(session, cover_write.publication)
            raise


def _record_v2_results(
    session: Session, row: InboxItem, result: object
) -> tuple[bool, int, int]:
    """Upsert durable per-file V2 results after each child artifact commits."""
    expects_v2_results = _json_dict(row.manifest_json).get("schema_version") in (2, 3)
    if row.id is None or not isinstance(result, dict):
        return (not expects_v2_results), 0, int(expects_v2_results)
    items = result.get("items")
    if not isinstance(items, list):
        return (not expects_v2_results), 0, int(expects_v2_results)
    has_v2_items = False
    all_links_durable = True
    succeeded = 0
    failed = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        selection = item.get("source_selection_id")
        result_key = item.get("result_key")
        name = item.get("name")
        if not all(
            isinstance(value, str) and value for value in (selection, result_key, name)
        ):
            continue
        assert isinstance(selection, str)
        assert isinstance(result_key, str)
        assert isinstance(name, str)
        has_v2_items = True
        existing = session.exec(
            select(InboxItemResult).where(
                InboxItemResult.inbox_item_id == row.id,
                InboxItemResult.source_selection_id == selection,
                InboxItemResult.result_key == result_key,
            )
        ).first()
        model_id = (
            item.get("model_id") if isinstance(item.get("model_id"), int) else None
        )
        file_id = item.get("file_id") if isinstance(item.get("file_id"), int) else None
        link = (
            session.exec(
                select(ArtifactProvenanceLink).where(
                    ArtifactProvenanceLink.file_id == file_id
                )
            ).first()
            if file_id is not None
            else None
        )
        values = {
            "original_filename": name,
            "state": (
                "deduplicated"
                if item.get("deduplicated") and link is not None
                else "imported"
                if model_id is not None and link is not None
                else "failed"
            ),
            "model_id": model_id,
            "file_id": file_id,
            "provenance_source_id": link.provenance_source_id
            if link is not None
            else None,
            "error_code": item.get("error")
            if isinstance(item.get("error"), str)
            else None,
            "retryable": model_id is None or link is None,
            "updated_at": utcnow(),
        }
        if existing is None:
            session.add(
                InboxItemResult(
                    inbox_item_id=row.id,
                    source_selection_id=selection,
                    result_key=result_key,
                    **values,
                )
            )
        else:
            for key, value in values.items():
                setattr(existing, key, value)
            session.add(existing)
        if model_id is not None:
            all_links_durable = all_links_durable and link is not None
        if model_id is not None and link is not None:
            succeeded += 1
        else:
            failed += 1
    if not has_v2_items:
        return (not expects_v2_results), succeeded, failed + int(expects_v2_results)
    return all_links_durable, succeeded, failed


def _fail_import(
    item_id: int,
    exc: Exception,
    session_factory: SessionFactory,
    job_context: JobContext,
) -> None:
    with session_factory.scoped_session() as session:
        if not _lock_import_completion(
            session,
            item_id,
            JobExecution(
                job_context.job_id, job_context.attempt, job_context.execution_epoch
            ),
        ):
            return
        row = session.get(InboxItem, item_id)
        if row is not None:
            row.state = InboxItemState.FAILED
            row.error_code = safe_error(str(exc)) or "import_failed"
            row.retryable = True
            row.updated_at = utcnow()
            session.add(row)
            session.commit()


def retry(session: Session, row: InboxItem) -> InboxItem:
    if (
        row.state not in {InboxItemState.FAILED, InboxItemState.COMPLETED}
        or not row.retryable
    ):
        raise OperationError("pending_import_not_retryable", kind=ErrorKind.CONFLICT)
    manifest = _json_dict(row.manifest_json)
    if (
        row.id is not None
        and getattr(row.state, "value", row.state) == InboxItemState.COMPLETED.value
    ):
        failed_selection_ids = [
            result.source_selection_id
            for result in session.exec(
                select(InboxItemResult).where(
                    InboxItemResult.inbox_item_id == row.id,
                )
            ).all()
            if result.model_id is None and result.retryable
        ]
        if failed_selection_ids:
            manifest["selected_ids"] = list(dict.fromkeys(failed_selection_ids))
            row.manifest_json = json.dumps(manifest, separators=(",", ":"))
    row.state = (
        InboxItemState.REVIEW
        if bool(manifest) and row.manifest_json.strip() not in {"", "{}"}
        else InboxItemState.CAPTURED
    )
    if (
        row.state == InboxItemState.REVIEW
        and row.source_kind == InboxSourceKind.BROWSER
    ):
        if row.id is None:
            raise RuntimeError("persisted inbox item has no id")
        try:
            if row.job_id is not None:
                has_slots = (
                    session.exec(
                        select(CaptureUploadSlot.id).where(
                            CaptureUploadSlot.inbox_item_id == row.id
                        )
                    ).first()
                    is not None
                )
                if has_slots:
                    staging_leases.return_capture_slots_to_review(
                        session, inbox_item_id=row.id, job_id=row.job_id
                    )
                else:
                    staging_leases.return_inbox_lease_to_review(
                        session, inbox_item_id=row.id, job_id=row.job_id
                    )
            else:
                staging_leases.renew_review_lease(session, inbox_item_id=row.id)
        except staging_leases.StagingLeaseError as exc:
            raise OperationError("staging_expired", kind=ErrorKind.CONFLICT) from exc
    row.error_code = None
    row.retryable = False
    row.completion = None
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _release_inbox_staging(session: Session, row: InboxItem) -> bool:
    lease = session.exec(
        select(StagingLease)
        .where(
            StagingLease.path == row.staging_key,
        )
        .limit(1)
    ).first()
    if lease is not None:
        owned = (row.job_id is not None and lease.job_id == row.job_id) or (
            row.id is not None and lease.inbox_item_id == row.id
        )
        if not owned:
            return False
        return staging_cleanup.release_lease(session, lease)
    if row.staging_key:
        unlink_managed_file(row.staging_key, settings.incoming_dir)
    return True


def dismiss(session: Session, row: InboxItem) -> None:
    if row.state in {InboxItemState.RESOLVING, InboxItemState.IMPORTING}:
        raise OperationError("pending_import_busy", kind=ErrorKind.CONFLICT)
    if row.source_kind == InboxSourceKind.BROWSER and row.id is not None:
        has_capture_slots = session.exec(
            select(CaptureUploadSlot.id).where(
                CaptureUploadSlot.inbox_item_id == row.id
            )
        ).first()
        if has_capture_slots is not None:
            released = _cleanup_capture_slots(session, row)
        elif row.state == InboxItemState.COMPLETED:
            released = _dismiss_completed_browser_staging(session, row)
        else:
            released = _dismiss_browser_lease(session, row)
        if not released:
            raise OperationError("staging_cleanup_failed", kind=ErrorKind.CONFLICT)
        row.staging_key = None
        row.job_id = None
    elif row.staging_key:
        path = Path(row.staging_key)
        if not _release_inbox_staging(session, row):
            raise OperationError("staging_cleanup_failed", kind=ErrorKind.CONFLICT)
        try:
            path.parent.rmdir()
        except OSError:
            pass
        row.staging_key = None
    row.state = InboxItemState.DISMISSED
    row.updated_at = utcnow()
    session.add(row)
    session.commit()


def _dismiss_completed_browser_staging(session: Session, row: InboxItem) -> bool:
    """Dismiss terminal browser staging after import cleanup already ran.

    V2 capture completion removes its slot and lease rows before leaving the
    terminal inbox reference to the job for polling/history. In that case
    there is no lease left to return. Legacy browser uploads still retain a
    job-owned review lease and use the normal exact-identity cleanup path.
    """
    if row.job_id is None:
        return True
    has_job_lease = session.exec(
        select(StagingLease.id).where(StagingLease.job_id == row.job_id)
    ).first()
    if has_job_lease is None:
        return True
    return _dismiss_browser_lease(session, row)


def _dismiss_browser_lease(session: Session, row: InboxItem) -> bool:
    """Return a failed job lease to inbox ownership before exact dismissal."""
    assert row.id is not None
    try:
        if row.job_id is not None:
            staging_leases.return_inbox_lease_to_review(
                session, inbox_item_id=row.id, job_id=row.job_id
            )
        return staging_leases.dismiss_review_lease(session, inbox_item_id=row.id)
    except staging_leases.StagingLeaseNotFoundError as exc:
        # Expiry reconciliation can remove an already-missing staged file and
        # its lease before the user dismisses the terminal review row. With no
        # lease and no bytes left, there is no owned resource to clean; retain
        # the fail-closed behavior if a path still exists.
        if row.staging_key is None:
            return True
        try:
            Path(row.staging_key).lstat()
        except FileNotFoundError:
            return True
        except OSError:
            pass
        raise OperationError("staging_cleanup_failed", kind=ErrorKind.CONFLICT) from exc
    except staging_leases.StagingLeaseExpired as exc:
        raise OperationError("staging_expired", kind=ErrorKind.CONFLICT) from exc
    except staging_leases.StagingLeaseError as exc:
        raise OperationError("staging_cleanup_failed", kind=ErrorKind.CONFLICT) from exc


def reconcile_interrupted_items() -> int:
    completed_imports: list[tuple[int, JobExecution]] = []
    with get_session_factory().scoped_session() as session:
        # Capture slot publication is independent of inbox state. Recover all
        # durable slot intents before interrupted imports are retried/dismissed.
        # Startup historically invokes this function before composing the
        # storage adapter. Defer only the storage portion in that narrow
        # window; upload retry/dismiss and the post-bind recovery pass still
        # use the same exact backend reconciliation seam.
        try:
            backend = get_backend()
        except StorageBackendNotBound:
            backend = None
        if backend is not None:
            _reconcile_storage_publications(session, backend)
        rows = session.exec(
            select(InboxItem).where(
                col(InboxItem.state).in_(
                    (InboxItemState.RESOLVING, InboxItemState.IMPORTING)
                )
            )
        ).all()
        settled = 0
        for row in rows:
            job = registry.get(row.job_id) if row.job_id else None
            if row.state == InboxItemState.RESOLVING and job is None:
                # A resolve has no Job row of its own to resume; hand it back to
                # the resolve source, which finds CAPTURED items by itself.
                row.state = InboxItemState.CAPTURED
            elif job is not None and not job.terminal:
                # The reconciler resumes an interrupted Job; nothing to settle.
                continue
            elif (
                row.state == InboxItemState.IMPORTING
                and job is not None
                and job.state == "completed"
                and job.model_id is not None
            ):
                if row.id is not None and row.job_id is not None:
                    job_row = registry.row(session, row.job_id)
                    assert job_row is not None
                    completed_imports.append(
                        (
                            row.id,
                            JobExecution(
                                job_row.id, job_row.attempts, job_row.execution_epoch
                            ),
                        )
                    )
                continue
            else:
                row.state = InboxItemState.FAILED
                row.error_code = "import_interrupted"
                row.retryable = True
            row.updated_at = utcnow()
            session.add(row)
            settled += 1
        session.commit()
    for item_id, execution in completed_imports:
        # Preserve every durable terminalization step: per-file results,
        # optional source cover, capture receipt cleanup, and rollback rules.
        _finish_import(item_id, execution, get_session_factory())
    _recover_completed_capture_cleanups()
    return settled + len(completed_imports)


def _recover_completed_capture_cleanups() -> int:
    """Finish only the durable cleanup for completed browser captures.

    A process can commit the imported Model and result rows before the final
    capture-slot cleanup transaction succeeds.  Those items must not be sent
    through ingestion again: the imported result is already authoritative.
    Each item gets its own transaction so an unproven cleanup rolls back all
    lease/intent mutations and leaves the warning visible for a later retry.
    """
    with get_session_factory().scoped_session() as session:
        item_ids = session.exec(
            select(InboxItem.id).where(
                InboxItem.state == InboxItemState.COMPLETED,
                col(InboxItem.retryable).is_(True),
                InboxItem.error_code == "capture_upload_cleanup_pending",
            )
        ).all()

    recovered = 0
    for item_id in item_ids:
        if item_id is None:
            continue
        with get_session_factory().scoped_session() as session:
            row = session.get(InboxItem, item_id)
            if (
                row is None
                or row.state != InboxItemState.COMPLETED
                or not row.retryable
                or row.error_code != "capture_upload_cleanup_pending"
            ):
                continue
            if not _cleanup_capture_slots(session, row):
                session.rollback()
                continue
            row.error_code = None
            row.retryable = False
            row.updated_at = utcnow()
            session.add(row)
            try:
                session.commit()
            except SQLAlchemyError:
                # The item stays retryable; the next recovery pass tries again.
                session.rollback()
                logger.warning(
                    "capture upload cleanup recovery could not commit item_id=%s",
                    item_id,
                    exc_info=True,
                )
                continue
            recovered += 1
    return recovered


def _reconcile_storage_publications(session: Session, backend: StorageBackend) -> int:
    """Reconcile storage intents in one caller-owned DB transaction."""
    recovered = staging_leases.reconcile_capture_slots(session, backend)
    # Publication recovery handles objects that reached the backend before a
    # process died. Any remaining lease-owned deterministic spool is a request
    # partial and can be removed by inode proof; unknown directory contents are
    # never discovered or deleted.
    staging_leases.reconcile_capture_staging(session)
    recovered += source_covers.reconcile_pending(session, backend)
    session.commit()
    return recovered


def reconcile_storage_publications() -> int:
    """Run receipt recovery after the storage backend has been composed.

    Application startup historically invokes inbox recovery before binding the
    backend. The composition root can call this explicit pass immediately
    after binding, while request retry/dismiss paths remain self-healing.
    """
    backend = get_backend()
    with get_session_factory().scoped_session() as session:
        return _reconcile_storage_publications(session, backend)


def _item_id(subject_key: str) -> int:
    prefix, _, value = subject_key.partition("/")
    if prefix != "inbox_item" or not value.isdigit():
        raise ValueError(f"not_a_pending_import:{subject_key}")
    return int(value)


class ResolveSource:
    """Captured URL imports that still need resolving to a manifest.

    Pull, so a capture never depends on the request that created it having
    dispatched anything: every CAPTURED item with a source URL is pending.
    """

    def pending(self, session: Session, *, now, limit: int):
        from app.db.models import WorkPriority
        from app.modules.work.contracts import WorkItem

        rows = session.exec(
            select(InboxItem.id, InboxItem.owner_user_id)
            .where(
                InboxItem.state == InboxItemState.CAPTURED,
                col(InboxItem.source_url).is_not(None),
                col(InboxItem.capture_request_key).is_(None),
                ~select(CaptureUploadSlot.id)
                .where(CaptureUploadSlot.inbox_item_id == InboxItem.id)
                .exists(),
            )
            .order_by(col(InboxItem.id))
            .limit(limit)
        ).all()
        return [
            WorkItem(
                subject_key=f"inbox_item/{item_id}",
                priority=WorkPriority.INTERACTIVE,
                owner_user_id=owner,
            )
            for item_id, owner in rows
        ]

    def next_due(self, session: Session, *, now):
        return None


def _resolve_step(ctx) -> None:
    from app.modules.work.async_steps import run_async

    run_async(
        resolve(
            _item_id(ctx.subject_key),
            owner=scratch_windows.JobWindowOwner(ctx.job_id, ctx.execution_epoch),
            session_factory=get_session_factory(),
        )
    )


def _import_step(ctx) -> None:
    run_import_job(_item_id(ctx.subject_key), ctx)


def _withdraw(session: Session, subject_key: str) -> None:
    """Cancelling a Pending Import's Job fails the item; the user may dismiss it."""
    row = session.get(InboxItem, _item_id(subject_key))
    if row is None or row.state not in {
        InboxItemState.CAPTURED,
        InboxItemState.RESOLVING,
        InboxItemState.IMPORTING,
    }:
        return
    row.state = InboxItemState.FAILED
    row.error_code = "cancelled"
    row.retryable = True
    row.updated_at = utcnow()
    session.add(row)


def _failed(session: Session, subject_key: str, reason: str) -> None:
    row = session.get(InboxItem, _item_id(subject_key))
    if row is None or row.state not in {
        InboxItemState.RESOLVING,
        InboxItemState.IMPORTING,
    }:
        return
    row.state = InboxItemState.FAILED
    row.error_code = safe_error(reason) or "import_failed"
    # Damaged stored data reads the same on every attempt.
    row.retryable = row.error_code != _DATA_UNREADABLE
    row.updated_at = utcnow()
    session.add(row)


def _retention() -> dict[str, int]:
    return {
        "history": prune_history(),
        "browser_leases": prune_expired_browser_leases(),
    }


def definitions():
    from app.db.models import LaneName
    from app.modules.work.contracts import JobDefinition, Step
    from app.modules.work.sources import fixed, scheduled

    return [
        scheduled(
            JobKind.INGESTION_INBOX_RETENTION,
            cron=fixed("35 * * * *"),
            run=_retention,
            label="Pending Import retention",
        ),
        JobDefinition(
            name=JobKind.INGESTION_INBOX_RESOLVE,
            lane=LaneName.NETWORK,
            steps=(
                Step(f"{JobKind.INGESTION_INBOX_RESOLVE.value}.run", _resolve_step),
            ),
            source=ResolveSource(),
            cancel=_withdraw,
            on_failure=_failed,
            # Pending Imports own their retry (it may reselect files): the
            # Job's own retry defers to that flow.
            retry=lambda _session, _subject: False,
            label="Pending Import resolution",
        ),
        JobDefinition(
            name=JobKind.INGESTION_INBOX_IMPORT,
            lane=LaneName.NETWORK,
            steps=(Step(f"{JobKind.INGESTION_INBOX_IMPORT.value}.run", _import_step),),
            cancel=_withdraw,
            on_failure=_failed,
            retry=lambda _session, _subject: False,
            label="Pending Imports",
            adds_to_library=True,
        ),
    ]
