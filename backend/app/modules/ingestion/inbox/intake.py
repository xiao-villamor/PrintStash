"""How a Pending Import comes into being.

Owns the creation of an item from a URL or from browser-selected bytes, and the
rule that decides what a new capture does about earlier ones of its source.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import urlsplit

from printstash_core.imports import (
    CaptureContractError,
    CaptureManifestV2,
    CaptureSource,
)
from sqlalchemy import update as sql_update
from sqlmodel import Session, col, or_, select

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.metrics import record_capture_operation
from app.core.time import utcnow
from app.db.models import (
    SUFFIX_TO_FILE_TYPE,
    CaptureUploadSlot,
    InboxImportIntent,
    InboxItem,
    InboxItemState,
    InboxReviewReason,
    InboxSourceKind,
    User,
)
from app.db.pending_import_lifecycle import PENDING_IMPORT
from app.db.session import get_session_factory
from app.modules.ingestion import import_resolvers, importer, staging_leases
from app.modules.ingestion.inbox import access, capture_sources, disposal
from app.modules.storage import storage
from app.modules.storage.capacity import CapacityManager, CapacityResource
from app.modules.work.jobs import safe_item
from app.schemas.inbox import InboxItemCreate


def _open_captures_of_source(
    session: Session, user: User, source_url: str
) -> list[InboxItem]:
    """The user's live Pending Imports of this publication, serialized with creation.

    Touching the user row takes the write lock that serializes them, on SQLite too.
    """
    session.exec(
        sql_update(User)
        .where(col(User.id) == user.id)
        .values(updated_at=col(User.updated_at))
        .execution_options(synchronize_session=False)
    )
    matches = col(InboxItem.source_url) == source_url
    identity = capture_sources.publication_key(source_url)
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


def capture_intent(
    session: Session,
    user: User,
    source_url: str,
    collection_id: int | None,
    intent: InboxImportIntent | None,
    import_again: bool,
) -> tuple[InboxImportIntent, InboxReviewReason | None]:
    """What a new capture will do once ready, and why it needs a review first.

    A transfer the extension never finalized blocks nothing: the popup closed, a
    download failed or the selection changed. The new capture replaces it through the
    exact slot and lease release of an ordinary dismissal. Dismissal commits, which
    ends the serialization, so the check runs once more and refuses anything that
    appeared in the gap.
    """
    reason = None
    if intent is not None:
        previous = _open_captures_of_source(session, user, source_url)
        abandoned = [
            row for row in previous if _is_unfinalized_browser_transfer(session, row)
        ]
        if abandoned and len(abandoned) == sum(
            row.state != InboxItemState.COMPLETED for row in previous
        ):
            for row in abandoned:
                disposal.dismiss(session, row)
            previous = _open_captures_of_source(session, user, source_url)
        if any(row.state != InboxItemState.COMPLETED for row in previous):
            raise OperationError("capture_already_pending", kind=ErrorKind.CONFLICT)
        if previous and not import_again and intent == InboxImportIntent.IMPORT:
            reason = InboxReviewReason.ALREADY_IMPORTED
    if collection_id is not None:
        try:
            access.require_target(session, user, collection_id)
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
    source_url = capture_sources.sanitize_source_url(payload.url)
    source = capture_sources.capture_source_draft(payload.capture_source, source_url)
    importer.validate_public_url(source_url)
    intent, reason = capture_intent(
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
        source_identity_key=capture_sources.publication_key(source_url),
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
    browser tab owns the site session. A direct-file URL is provenance only as well:
    the public-address rule stays on the separate URL download route.
    """
    if user.id is None:
        raise ValueError("not_authenticated")
    clean_url = capture_sources.sanitize_source_url(source_url)
    source = capture_sources.parse_capture_source(capture_source, clean_url)
    provider = import_resolvers.classify_page(clean_url)
    source_suffix = Path(urlsplit(clean_url).path).suffix.lower()
    direct_file = provider is None and (
        source_suffix == ".zip" or source_suffix in SUFFIX_TO_FILE_TYPE
    )
    if (
        source is None
        and provider not in {"makerworld", "makerworld_cn"}
        and not direct_file
    ):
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
        source_identity_key=capture_sources.publication_key(clean_url),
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
        PENDING_IMPORT.enter(row, InboxItemState.REVIEW)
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
