"""How a captured URL becomes a manifest to review.

Owns the resolve attempt: its claim on the item, the provider or download that
answers it, and the bytes of an attempt that lost its item.
"""

from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path
from typing import Any

from sqlalchemy import update as sql_update
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.time import utcnow
from app.db.models import CaptureUploadSlot, InboxItem, InboxItemState, StagingLease
from app.db.session import SessionFactory, get_session_factory
from app.modules.ingestion import (
    import_resolvers,
    importer,
    scratch_windows,
    staging_leases,
)
from app.modules.ingestion.inbox import capture_sources, review
from app.modules.ingestion.inbox.lifecycle import PENDING_IMPORT
from app.modules.storage import storage
from app.modules.storage.storage_paths import unlink_managed_file
from app.modules.work.jobs import safe_error, safe_item


def _managed_staging(item_id: int, source: Path) -> Path:
    """Copy a downloaded source into the staging directory its item owns.

    The managed copy is complete and create-only. A source that cannot be removed is
    left as a duplicate rather than losing the durable staging reference.
    """
    directory = settings.incoming_dir / "inbox" / str(item_id)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"source{source.suffix.lower()}"
    with source.open("rb") as incoming:
        storage.stream_to_path(incoming, target)
    try:
        source.unlink()
    except OSError:
        pass
    return target


def _begin_resolve(item_id: int) -> tuple[bool, str | None, int | None]:
    """Claim the item for this attempt: whether it started, its URL and its owner.

    RESOLVING is accepted so an interrupted resolve Job resumes its own work; the
    Job's active-subject claim keeps it the only resolver.
    """
    with get_session_factory().scoped_session() as session:
        row = session.get(InboxItem, item_id)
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
        PENDING_IMPORT.enter(row, InboxItemState.RESOLVING)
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
    """Publish the manifest for review, unless the item moved on meanwhile.

    Resolution runs outside the request transaction. The state predicate prevents a
    stale resolver from resurrecting an item dismissed while its network work was in
    flight.
    """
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

        result = session.exec(
            sql_update(InboxItem)
            .where(
                col(InboxItem.id) == item_id,
                col(InboxItem.state) == InboxItemState.RESOLVING,
            )
            .values(**values)
        )
        if result.rowcount != 1:
            session.rollback()
            _discard_resolve_staging(session, item_id, managed)
            session.commit()
            return
        session.refresh(row)
        review.finish_ready_capture(session, row)


def _discard_resolve_staging(
    session: Session, item_id: int, managed: Path | None
) -> None:
    """Release bytes produced by a resolver that lost its state race.

    A resolver normally owns no lease until review publication. If a caller
    supplied a lease for the exact managed path, use the lease's identity-aware
    cleanup instead of unlinking blindly; otherwise remove only the managed
    scratch file beneath the configured incoming root. A concurrent ownership transfer
    keeps the lease as the durable record of the bytes, which are then kept.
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
            PENDING_IMPORT.enter(row, InboxItemState.FAILED)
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
                        "page_url": capture_sources.sanitize_source_url(
                            member.page_url
                        ),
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
