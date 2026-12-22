"""How an import run settles its Pending Import.

Owns the per-file results, the covers, the release of the captured bytes and the
terminal state, written together under the Job's authority.
"""

from __future__ import annotations

from sqlmodel import Session, select

from app.core.config import settings
from app.core.time import utcnow
from app.db.models import (
    ArtifactProvenanceLink,
    CaptureUploadSlot,
    CaptureUploadSlotState,
    InboxItem,
    InboxItemCompletion,
    InboxItemResult,
    InboxItemResultState,
    InboxItemState,
    ModelProvenanceSource,
)
from app.db.session import SessionFactory
from app.modules.ingestion.inbox import capture_slots, disposal, stored_data
from app.modules.library import source_covers
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import abandon_publication
from app.modules.work.contracts import JobContext, JobExecution
from app.modules.work.jobs import TERMINAL_STATES, safe_error
from app.modules.work.jobs import jobs as registry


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
    manifest = stored_data.stored_manifest(row.manifest_json)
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


def finish_import(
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
            results_durable, succeeded, failed = record_v2_results(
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
                    if disposal.release_inbox_staging(session, row):
                        row.staging_key = None
                    else:
                        row.error_code = "capture_upload_cleanup_pending"
                        row.retryable = True
                for cover_write in cover_writes:
                    source_covers.attach_candidate(session, cover_write)
                for stale in stale_images:
                    source_covers.detach_stale_image(session, stale)
                if not row.retryable and not capture_slots.cleanup_capture_slots(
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


def record_v2_results(
    session: Session, row: InboxItem, result: object
) -> tuple[bool, int, int]:
    """Upsert durable per-file V2 results after each child artifact commits."""
    expects_v2_results = stored_data.stored_manifest(row.manifest_json).get(
        "schema_version"
    ) in (2, 3)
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


def fail_import(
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
