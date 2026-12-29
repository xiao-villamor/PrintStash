"""The decision to import a reviewed item.

Owns the choices saved on an item, its acceptance as a queued Job with the
transfer of its staged bytes, and the retry that returns it to review.
"""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import (
    SUFFIX_TO_FILE_TYPE,
    CaptureUploadSlot,
    InboxGrouping,
    InboxImportIntent,
    InboxItem,
    InboxItemResult,
    InboxItemState,
    InboxReviewReason,
    InboxSourceKind,
    JobKind,
    User,
)
from app.modules.ingestion import staging_leases
from app.modules.ingestion.inbox import access, stored_data
from app.modules.ingestion.inbox.lifecycle import PENDING_IMPORT
from app.modules.library import taxonomy
from app.modules.work import service as work_service
from app.modules.work.jobs import safe_item
from app.modules.work.submission import nudge_after_commit
from app.schemas.inbox import InboxItemUpdate


def update(
    session: Session, user: User, row: InboxItem, payload: InboxItemUpdate
) -> InboxItem:
    """Save the choices made while reviewing an item.

    An empty V2 selection means the manifest default, all files, as it does at import
    time. That resolved selection is stored, since the strict V2 contract rejects
    ``[]``.
    """
    if row.state in {
        InboxItemState.IMPORTING,
        InboxItemState.COMPLETED,
        InboxItemState.DISMISSED,
    }:
        raise OperationError("pending_import_not_editable", kind=ErrorKind.CONFLICT)
    resolved_selection: list[str] | None = None
    if payload.selected_ids is not None:
        resolved_selection = stored_data.validate_import_selection(
            row, payload.selected_ids
        )
    if payload.grouping is not None:
        if (
            payload.grouping is not InboxGrouping.SEPARATE
            and stored_data.stored_manifest(row.manifest_json).get("kind")
            == "collection"
        ):
            raise OperationError(
                "pending_import_grouping_unsupported", kind=ErrorKind.UNPROCESSABLE
            )
        row.grouping = payload.grouping
    if payload.title is not None:
        row.display_title = safe_item(payload.title)
    if "collection_id" in payload.model_fields_set:
        access.require_target(session, user, payload.collection_id)
        row.target_collection_id = payload.collection_id
    if payload.tags is not None:
        row.requested_tags_json = json.dumps(payload.tags[:100])
    if resolved_selection is not None:
        manifest = stored_data.stored_manifest(row.manifest_json)
        manifest["selected_ids"] = resolved_selection[:500]
        row.manifest_json = json.dumps(manifest, separators=(",", ":"))
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def begin_ready_import(session: Session, row: InboxItem) -> None:
    """Validate a saved capture and queue it without asking for the choices again."""
    manifest = stored_data.stored_manifest(row.manifest_json)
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
                    access.require_target(session, owner, row.target_collection_id)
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


def finish_ready_capture(session: Session, row: InboxItem) -> None:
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
    access.require_target(session, user, row.target_collection_id)
    selected = stored_data.validate_import_selection(row, selected_ids)
    manifest = stored_data.stored_manifest(row.manifest_json)
    manifest["selected_ids"] = selected
    row.manifest_json = json.dumps(manifest, separators=(",", ":"))
    PENDING_IMPORT.enter(row, InboxItemState.IMPORTING)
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
            PENDING_IMPORT.enter(fresh, InboxItemState.FAILED)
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


def retry(session: Session, row: InboxItem) -> InboxItem:
    if (
        row.state not in {InboxItemState.FAILED, InboxItemState.COMPLETED}
        or not row.retryable
    ):
        raise OperationError("pending_import_not_retryable", kind=ErrorKind.CONFLICT)
    manifest = stored_data.stored_manifest(row.manifest_json)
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
    PENDING_IMPORT.enter(
        row,
        InboxItemState.REVIEW
        if bool(manifest) and row.manifest_json.strip() not in {"", "{}"}
        else InboxItemState.CAPTURED,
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
