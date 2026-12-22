"""The step of an accepted import's Job.

Owns the run: it rebuilds the import from the stored item, picks the source each
kind of manifest is read from, and hands the outcome to completion.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from printstash_core.imports import parse_capture_manifest
from sqlmodel import Session, select

from app.core.cancellation import checkpoint
from app.core.errors import OperationError
from app.core.logging import get_logger
from app.db.models import CaptureUploadSlot, Collection, InboxItem, InboxItemState
from app.db.session import SessionFactory, get_session_factory
from app.modules.ingestion import import_resolvers, importer
from app.modules.ingestion.batch_contracts import ArchiveSource
from app.modules.ingestion.inbox import batch_import, completion, stored_data
from app.modules.work.contracts import JobContext, JobOutcome
from app.modules.work.jobs import failure_of

logger = get_logger(__name__)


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
        flow = batch_import.InboxBatchImport(
            item_id, context, session_factory, job_context
        )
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
                resolved = batch_import.local_resolved_asset(
                    v2, file_id, file=files[file_id]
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
        elif v2 is not None and staging_key:
            source = Path(staging_key)
            files = {file.id: file for file in v2.files}
            wanted = [file_id for file_id in selected if file_id in files] or list(
                files
            )
            if source.suffix.lower() == ".zip":
                resolved = batch_import.local_resolved_asset(
                    v2, wanted[0], file=files[wanted[0]]
                )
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
                resolved = batch_import.local_resolved_asset(v2, wanted[0])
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
                    resolved = batch_import.local_resolved_asset(
                        v2, file_id, file=files[file_id]
                    )
                    source_id = batch_import.source_identity(
                        resolved.source_item_id, file_id
                    )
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
                                batch_import.zip_result_key(file_id, spec.display_name),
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
                        batch_import.source_identity(
                            resolved.source_item_id, resolved.source_selection_id
                        ),
                        resolved.source_selection_id,
                        resolved.source_filename,
                    )
                    with flow.source(spec, resolved):
                        await flow.remote(
                            batch_import.source_identity(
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
                            batch_import.source_identity(source_url, file.file_id)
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
                                batch_import.source_identity(source_url, file.file_id),
                                file.file_id,
                                file.name,
                            )
                            with flow.source(spec):
                                await flow.remote(
                                    batch_import.source_identity(
                                        source_url, file.file_id
                                    ),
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
        completion.finish_import(item_id, flow.execution, session_factory)
    except Exception as exc:
        job_context.finish(JobOutcome.FAILED, error=failure_of(exc), retryable=True)
        completion.fail_import(item_id, exc, session_factory, job_context)


def _import_context(session: Session, row: InboxItem, job_id: str) -> dict[str, Any]:
    collection = (
        session.get(Collection, row.target_collection_id)
        if row.target_collection_id
        else None
    )
    manifest = stored_data.stored_manifest(row.manifest_json)
    return {
        "manifest": manifest,
        "selected": stored_data.selected_ids(row.manifest_json),
        "source_url": row.source_url,
        "staging_key": row.staging_key,
        "job_id": job_id,
        "collection_path": collection.path if collection else None,
        "tags": ",".join(stored_data.requested_tags(row.requested_tags_json)) or None,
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
