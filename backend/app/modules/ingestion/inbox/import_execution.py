"""The step of an accepted import's Job.

Owns the run: it rebuilds the import from the stored item, picks the source each
kind of manifest is read from, and hands the outcome to completion.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from printstash_core.imports import (
    CaptureManifest,
    ResolvedAsset,
    parse_capture_manifest,
)
from printstash_core.imports.contracts import CaptureFile
from sqlmodel import Session, select

from app.core.cancellation import checkpoint
from app.core.errors import OperationError
from app.core.logging import get_logger
from app.db.models import CaptureUploadSlot, Collection, InboxItem, InboxItemState
from app.db.session import SessionFactory, get_session_factory
from app.modules.ingestion import import_resolvers, importer
from app.modules.ingestion.batch_contracts import ArchiveSource
from app.modules.ingestion.inbox import (
    batch_import,
    completion,
    grouping,
    stored_data,
)
from app.modules.work.contracts import JobContext, JobOutcome
from app.modules.work.jobs import failure_of

logger = get_logger(__name__)


def run_import_job(item_id: int, job_context: JobContext) -> None:
    """The ``ingestion.inbox_import`` step: rebuild the import from the item and run it.

    Everything is re-read from the Pending Import on every attempt, so a Job
    interrupted mid-import resumes it: files an earlier attempt committed are
    skipped by their ingestion keys. Unreadable stored data finishes the Job as
    failed, and the definition's failure hook moves the item to FAILED with that code.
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
            logger.error("pending import %s has unreadable stored data", item_id)
            job_context.finish(JobOutcome.FAILED, error=exc.code, retryable=False)
            return
    run_async(_run_import(item_id, context, session_factory, job_context=job_context))


def _selected_or_all(
    selected: list[str], available: Sequence[str] | Mapping[str, object]
) -> list[str]:
    """The stored selection still offered, or everything when none of it is."""
    return [choice for choice in selected if choice in available] or list(available)


def _stored_capture(manifest: dict[str, Any]) -> CaptureManifest | None:
    """The versioned capture contract, or None for a manifest that predates it."""
    if manifest.get("schema_version") not in (2, 3):
        return None
    try:
        return parse_capture_manifest(manifest)
    except ValueError as exc:
        raise importer.ImportError_("capture_manifest_invalid") from exc


def _import_uploaded_slots(
    flow: batch_import.InboxBatchImport,
    context: batch_import.ImportContext,
    capture: CaptureManifest,
) -> None:
    """Files the extension uploaded one by one, each from its own slot."""
    source_url = context["source_url"]
    files = {file.id: file for file in capture.files}
    for file_id in _selected_or_all(context["selected"], files):
        checkpoint(force=True)
        resolved = batch_import.local_resolved_asset(
            capture, file_id, file=files[file_id]
        )
        spec = importer.direct_entry_spec(
            batch_import.source_identity(source_url, file_id),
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


def _import_staged_capture(
    flow: batch_import.InboxBatchImport,
    context: batch_import.ImportContext,
    capture: CaptureManifest,
    source: Path,
) -> None:
    """The single browser upload behind a capture: one file, or an archive of them."""
    source_url = context["source_url"]
    files = {file.id: file for file in capture.files}
    wanted = _selected_or_all(context["selected"], files)
    if source.suffix.lower() == ".zip":
        resolved = batch_import.local_resolved_asset(
            capture, wanted[0], file=files[wanted[0]]
        )
        spec = importer.direct_entry_spec(source_url, wanted[0], files[wanted[0]].name)
        with flow.source(spec, resolved):
            flow.archive(
                source,
                [files[file_id].name for file_id in wanted],
                source_url,
                manifest=capture,
            )
    else:
        resolved = batch_import.local_resolved_asset(capture, wanted[0])
        spec = importer.direct_entry_spec(
            source_url, resolved.source_selection_id, resolved.source_filename
        )
        with flow.source(spec, resolved):
            flow.copy(source, spec, resolved)


def _import_staged_archive(
    flow: batch_import.InboxBatchImport, context: batch_import.ImportContext
) -> None:
    """An archive kept in staging while its contents were reviewed."""
    source_url, staging_key = context["source_url"], context["staging_key"]
    if not staging_key:
        raise importer.ImportError_("staging_expired")
    entries = [entry["id"] for entry in context["manifest"].get("entries", [])]
    wanted = _selected_or_all(context["selected"], entries)
    spec = importer.direct_entry_spec(source_url, source_url, Path(staging_key).name)
    with flow.source(spec):
        flow.archive(Path(staging_key), wanted, source_url)


def _import_staged_file(
    flow: batch_import.InboxBatchImport, context: batch_import.ImportContext
) -> None:
    """A single browser upload without a versioned capture."""
    staging_key = context["staging_key"]
    filename = context["manifest"].get("filename")
    if not staging_key or not isinstance(filename, str):
        raise importer.ImportError_("staging_expired")
    spec = importer.direct_entry_spec(context["source_url"], filename, filename)
    with flow.source(spec):
        flow.copy(Path(staging_key), spec)


def _provider_file_confirmed(
    flow: batch_import.InboxBatchImport, file: CaptureFile, resolved: ResolvedAsset
) -> bool:
    """Whether an earlier attempt already imported everything this file yields."""
    source_id = batch_import.source_identity(resolved.source_item_id, file.id)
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
                batch_import.zip_result_key(file.id, spec.display_name),
            )
            for spec in children
        ]
        return all(reused)
    spec = importer.direct_entry_spec(source_id, file.id, file.name)
    return any(record.key == spec.key for record in retained) and flow.confirmed(
        spec, resolved
    )


async def _import_provider_files(
    flow: batch_import.InboxBatchImport,
    context: batch_import.ImportContext,
    capture: CaptureManifest,
) -> None:
    """Files of a versioned capture that the server downloads from the provider."""
    files = {file.id: file for file in capture.files}
    unfinished = [
        file_id
        for file_id in context["selected"] or list(capture.selected_ids)
        if not _provider_file_confirmed(
            flow,
            files[file_id],
            batch_import.local_resolved_asset(capture, file_id, file=files[file_id]),
        )
    ]
    if not unfinished:
        return
    resolved_assets = await import_resolvers.resolve_selected_assets(
        context["source_url"],
        capture,
        unfinished,
        import_resolvers.ProviderResolutionContext(
            owner_user_id=context["owner_id"],
            session_factory=flow.factory,
        ),
    )
    for resolved in resolved_assets:
        checkpoint(force=True)
        source_id = batch_import.source_identity(
            resolved.source_item_id, resolved.source_selection_id
        )
        spec = importer.direct_entry_spec(
            source_id, resolved.source_selection_id, resolved.source_filename
        )
        with flow.source(spec, resolved):
            await flow.remote(
                source_id,
                resolved.source_selection_id,
                resolved.source_filename,
                resolved.download_url,
                resolved,
            )


async def _import_listed_files(
    flow: batch_import.InboxBatchImport, context: batch_import.ImportContext
) -> None:
    """Files listed from a page before captures were versioned."""
    source_url = context["source_url"]
    files = {file["id"]: file for file in context["manifest"].get("files", [])}
    chosen = [
        import_resolvers.ModelFile(
            file_id=file_id,
            name=files[file_id]["name"],
            file_type=files[file_id]["file_type"],
            size=files[file_id].get("size"),
        )
        for file_id in _selected_or_all(context["selected"], files)
    ]
    bundle_id = json.dumps(
        ["selection", source_url, sorted(file.file_id for file in chosen)],
        separators=(",", ":"),
    )
    if flow.confirmed_source(bundle_id):
        return
    unfinished = [
        file
        for file in chosen
        if not flow.confirmed_source(
            batch_import.source_identity(source_url, file.file_id)
        )
    ]
    if not unfinished:
        return
    for download in await import_resolvers.resolve_selected_sources(
        source_url, unfinished
    ):
        checkpoint(force=True)
        if isinstance(download, import_resolvers.SelectedFileDownload):
            source_id = batch_import.source_identity(source_url, download.file.file_id)
            selection, filename = download.file.file_id, download.file.name
        else:
            source_id = selection = bundle_id
            filename = "selection.zip"
        spec = importer.direct_entry_spec(source_id, selection, filename)
        with flow.source(spec):
            await flow.remote(source_id, selection, filename, download.url)


async def _import_page(
    flow: batch_import.InboxBatchImport, page_url: str, selection: str, name: str
) -> None:
    """The one download behind a page."""
    spec = importer.direct_entry_spec(page_url, selection, name)
    with flow.source(spec):
        link = await import_resolvers.resolve_page_url(page_url) or page_url
        await flow.remote(page_url, selection, spec.display_name, link)


async def _import_collection_members(
    flow: batch_import.InboxBatchImport, context: batch_import.ImportContext
) -> None:
    """The chosen pages of a provider collection."""
    members = {
        member["id"]: member for member in context["manifest"].get("members", [])
    }
    for member_id in _selected_or_all(context["selected"], members):
        checkpoint(force=True)
        member_url = members[member_id]["page_url"]
        if flow.confirmed_source(member_url):
            continue
        await _import_page(
            flow, member_url, member_id, members[member_id].get("title") or member_id
        )


async def _import_direct_download(
    flow: batch_import.InboxBatchImport, context: batch_import.ImportContext
) -> None:
    """The captured URL itself, when resolving it found nothing to choose from."""
    source_url = context["source_url"]
    if flow.confirmed_source(source_url):
        return
    name = (
        context["manifest"].get("title")
        or Path(urlsplit(source_url).path).name
        or "download"
    )
    await _import_page(flow, source_url, source_url, name)


async def _import_selection(
    flow: batch_import.InboxBatchImport, context: batch_import.ImportContext
) -> None:
    """Read the selection from wherever this kind of manifest keeps its bytes."""
    manifest = context["manifest"]
    staging_key = context["staging_key"]
    capture = _stored_capture(manifest)
    kind = manifest.get("kind")
    if capture is not None and context["slot_storage"]:
        _import_uploaded_slots(flow, context, capture)
    elif capture is not None and staging_key:
        _import_staged_capture(flow, context, capture, Path(staging_key))
    elif kind == "archive":
        _import_staged_archive(flow, context)
    elif kind == "browser_file":
        _import_staged_file(flow, context)
    elif kind == "model_files" and capture is not None:
        await _import_provider_files(flow, context, capture)
    elif kind == "model_files":
        await _import_listed_files(flow, context)
    elif kind == "collection":
        await _import_collection_members(flow, context)
    else:
        await _import_direct_download(flow, context)


async def _run_import(
    item_id: int,
    context: batch_import.ImportContext,
    session_factory: SessionFactory,
    *,
    job_context: JobContext,
) -> None:
    try:
        checkpoint(force=True)
        flow = batch_import.InboxBatchImport(
            item_id, context, session_factory, job_context
        )
        await _import_selection(flow, context)
        flow.batch.discovery_complete()
        flow.batch.finish(
            failure_code=flow.failure_code, supplement=grouping.group_imported(flow)
        )
        checkpoint(force=True)
        completion.finish_import(item_id, flow.execution, session_factory)
    except Exception as exc:
        job_context.finish(JobOutcome.FAILED, error=failure_of(exc), retryable=True)
        completion.fail_import(item_id, exc, session_factory, job_context)


def _import_context(
    session: Session, row: InboxItem, job_id: str
) -> batch_import.ImportContext:
    collection = (
        session.get(Collection, row.target_collection_id)
        if row.target_collection_id
        else None
    )
    manifest = stored_data.stored_manifest(row.manifest_json)
    return {
        "manifest": manifest,
        "selected": stored_data.selected_ids(row.manifest_json),
        "source_url": stored_data.captured_url(row),
        "staging_key": row.staging_key,
        "job_id": job_id,
        "collection_path": collection.path if collection else None,
        "tags": ",".join(stored_data.requested_tags(row.requested_tags_json)) or None,
        "owner_id": row.owner_user_id,
        "grouping": row.grouping,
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
