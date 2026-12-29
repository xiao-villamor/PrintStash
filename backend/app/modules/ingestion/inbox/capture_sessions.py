"""A browser capture while the extension is still sending it.

Owns the session: its replay-safe start, the declaration of each file and image,
and the finalization that hands the complete capture to review.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from printstash_core.imports import (
    CaptureContractError,
    CaptureManifestV2,
    parse_capture_manifest,
)
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    CaptureUploadSlot,
    CaptureUploadSlotState,
    InboxGrouping,
    InboxImportIntent,
    InboxItem,
    InboxItemState,
    InboxReviewReason,
    InboxSourceKind,
    User,
)
from app.modules.ingestion import importer, staging_leases
from app.modules.ingestion.inbox import (
    access,
    capture_sources,
    intake,
    review,
    stored_data,
    views,
)
from app.modules.ingestion.inbox.lifecycle import PENDING_IMPORT
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.work.jobs import safe_item
from app.schemas.inbox import (
    CaptureImageIntent,
    CaptureSessionCreate,
    CaptureUploadFileDeclaration,
    CaptureUploadSlotsCreate,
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
    source_url = capture_sources.sanitize_source_url(payload.source_url)
    source = capture_sources.capture_source_draft(payload.capture_source, source_url)
    assert source is not None
    intent, reason = intake.capture_intent(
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
        source_identity_key=capture_sources.publication_key(source_url),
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
    """Refuse a replayed capture whose cover is not the one already declared.

    A reload cannot restore the local File. Omitting the cover retains the original
    slot; a newly selected one must match it, never silently replace confirmed bytes.
    """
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


def _replayed_session(
    session: Session,
    replay: tuple[InboxItem, list[CaptureUploadSlot]],
    payload: CaptureSessionCreate,
) -> InboxItem:
    """The capture an earlier request opened, with the grouping this one names.

    Grouping stays out of the request hash: it is a preference about the outcome,
    and the user may change it before resuming an interrupted upload.
    """
    row, slots = replay
    _check_capture_cover_replay(slots, payload.cover)
    if (
        payload.grouping is not None
        and payload.grouping is not row.grouping
        and row.state is InboxItemState.CAPTURED
    ):
        row.grouping = payload.grouping
        session.add(row)
        session.commit()
        session.refresh(row)
    return row


def start_capture_session(
    session: Session, user: User, payload: CaptureSessionCreate
) -> InboxItem:
    """Open the browser capture this request names, or return the one it opened.

    Reopening a page may change its title or estimates. The first snapshot is kept
    for the request; only publication and file identities bind a replay.
    """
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
    source_url = capture_sources.sanitize_source_url(payload.source_url)
    source = capture_sources.capture_source_draft(payload.capture_source, source_url)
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
        return _replayed_session(session, replay, payload)
    intent, reason = intake.capture_intent(
        session,
        user,
        source_url,
        payload.collection_id,
        payload.on_ready,
        payload.import_again,
    )
    row = InboxItem(
        on_ready=intent,
        grouping=payload.grouping or InboxGrouping.SEPARATE,
        review_reason=reason,
        owner_user_id=user.id,
        target_collection_id=None
        if reason == InboxReviewReason.DESTINATION_NOT_EDITABLE
        else payload.collection_id,
        requested_tags_json=json.dumps(payload.tags),
        source_kind=InboxSourceKind.BROWSER,
        source_url=source_url,
        source_identity_key=capture_sources.publication_key(source_url),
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
        return _replayed_session(session, replay, payload)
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
    row = access.require_visible(session, user, item_id)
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
        manifest = parse_capture_manifest(
            stored_data.stored_manifest(row.manifest_json)
        )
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


def finalize_capture_upload(session: Session, user: User, item_id: int) -> InboxItem:
    row = access.require_visible(session, user, item_id)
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
    if not views.capture_recovery(session, user, item_id).recoverable:
        raise OperationError("staging_expired", kind=ErrorKind.CONFLICT)
    slots = list(
        session.exec(
            select(CaptureUploadSlot).where(CaptureUploadSlot.inbox_item_id == row.id)
        )
    )
    manifest = parse_capture_manifest(stored_data.stored_manifest(row.manifest_json))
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
    PENDING_IMPORT.enter(row, InboxItemState.REVIEW)
    row.updated_at = utcnow()
    review.finish_ready_capture(session, row)
    session.refresh(row)
    return row
