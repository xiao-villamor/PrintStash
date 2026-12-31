"""One Pending Import fed to the ingestion batch, a unit at a time.

Owns the hand-over of each selected file or archive entry: it holds the source
under the Job's authority, stages one disposable copy and acknowledges its result.
"""

from __future__ import annotations

import hashlib
import json
import uuid
import zipfile
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from typing import Any, TypedDict

from printstash_core.imports import CaptureManifest, ResolvedAsset, StagedAsset
from printstash_core.imports.contracts import CaptureFile
from sqlmodel import Session, select

from app.core.cancellation import OperationCancelled, checkpoint
from app.core.config import settings
from app.db.models import (
    CaptureUploadSlot,
    CaptureUploadSlotState,
    InboxGrouping,
    InboxItem,
    InboxItemResult,
    InboxItemState,
    IngestionEntryState,
    JobState,
    StagingLease,
)
from app.db.session import SessionFactory
from app.modules.ingestion import importer, scratch_windows, staging_leases
from app.modules.ingestion.batch_contracts import (
    ArchiveSource,
    EntryRecord,
    EntrySpec,
    StagedArchiveEntry,
)
from app.modules.ingestion.batch_session import StagedInput
from app.modules.ingestion.inbox import completion
from app.modules.storage import storage
from app.modules.storage.hashing import sha256_file
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.work.contracts import JobContext, JobExecution
from app.modules.work.jobs import jobs as registry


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


def zip_result_key(source_selection_id: str, entry_name: str) -> str:
    normalized = entry_name.replace("\\", "/").lstrip("/")
    raw = f"{source_selection_id}\x00{normalized}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class ImportContext(TypedDict):
    """What one attempt reads from the stored item before it touches any source."""

    manifest: dict[str, Any]
    selected: list[str]
    source_url: str
    staging_key: str | None
    job_id: str
    collection_path: str | None
    tags: str | None
    owner_id: int
    slot_storage: dict[str, str]
    grouping: InboxGrouping


class InboxBatchImport:
    """Consume a Pending Import's durable selections one disposable unit at a time."""

    def __init__(
        self,
        item_id: int,
        context: ImportContext,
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
            durable, _, _ = completion.record_v2_results(
                session, row, {"items": [item]}
            )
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
                    zip_result_key(asset.source_selection_id, failed.display_name)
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
                zip_result_key(resolved.source_selection_id, record.spec.display_name)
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
            self.lock_authority(session)

    def lock_authority(self, session: Session) -> InboxItem:
        """The item, locked for this attempt; raises once another one owns it."""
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
        return row

    @contextmanager
    def _source_custody(self, source: Path) -> Iterator[Path]:
        with self.factory.scoped_session() as session:
            self.lock_authority(session)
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
                self.lock_authority(session)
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
                    asset = local_resolved_asset(manifest, file.id, file=file)
                    captured[file.id] = asset
                    captured[file.name] = asset
                self._archive_assets = captured

            def capture(spec: EntrySpec) -> tuple[ResolvedAsset | None, str]:
                if resolved is not None:
                    return resolved, zip_result_key(
                        resolved.source_selection_id, spec.display_name
                    )
                if manifest is not None:
                    asset = captured.get(spec.display_name)
                    if asset is None:
                        raise importer.ImportError_("capture_manifest_invalid")
                    return asset, zip_result_key(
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
        """Download one selected source and import what it turns out to hold.

        The accepted manifest is the source intent. A response of unknown container kind
        becomes either one unit or frozen archive children.
        """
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
                    zip_result_key(selection, child.display_name)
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


def source_identity(source: str, selection: str) -> str:
    return json.dumps([source, selection], separators=(",", ":"))


def local_resolved_asset(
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
