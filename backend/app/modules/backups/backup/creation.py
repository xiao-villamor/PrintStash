"""Snapshot and archive creation under the maintenance operation lock."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import tarfile
import tempfile
import time
import uuid
from pathlib import Path

from sqlmodel import Session, create_engine

from app.core.config import settings
from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.session import get_session_factory
from app.modules.administration import audit
from app.modules.backups import backup_destination
from app.modules.backups.backup import archive_format, snapshot
from app.modules.backups.backup.archive_names import new_archive_name
from app.modules.backups.backup.contracts import BackupMeta, BackupProgress, BackupStage
from app.modules.storage import capacity_estimates
from app.modules.storage.capacity import CapacityManager
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_inventory import inventory
from app.modules.storage.storage_utils import ownership_snapshot
from app.runtime.maintenance import exclusive_backup_operation

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


@exclusive_backup_operation
def create_backup(
    *,
    trigger: backup_destination.BackupTrigger = backup_destination.BackupTrigger.MANUAL,
    job_id: str | None = None,
    progress: BackupProgress | None = None,
) -> BackupMeta:
    """Build one archive and durably account for every selected destination.

    ``job_id`` is the Job building it, recorded on the run so that Job alone
    settles the run if its attempt is lost.
    """
    from app.modules.backups import backup_runs

    snapshot.require_database_backup_support()
    backup_id = uuid.uuid4().hex[:12]
    timestamp = utcnow()
    archive_name = new_archive_name(backup_id, timestamp)
    selected = backup_runs.begin_run(
        backup_id=backup_id,
        archive_name=archive_name,
        trigger=trigger,
        created_at=timestamp,
        job_id=job_id,
    )
    if not selected.selected:
        backup_runs.finish_run(
            selected.run_id, error_code="backup_destination_required"
        )
        raise backup_runs.BackupRunError("backup_destination_required", selected.run_id)
    try:
        with get_session_factory().scoped_session() as capacity_session:
            estimate = inventory(capacity_session).unique_owned_bytes
        # The database file and WAL overlap the archive while snapshotting.
        estimate += snapshot.database_snapshot_size()
        with CapacityManager(get_session_factory()).hold(
            f"backup:{backup_id}",
            capacity_estimates.backup_create(estimate, Path(selected.local_directory)),
        ) as capacity_claim:
            meta = _create_selected_backup(
                selected,
                backup_id=backup_id,
                timestamp=timestamp,
                archive_name=archive_name,
                trigger=trigger,
                capacity_claim=capacity_claim,
                progress=progress,
            )
    except BaseException as exc:
        reason = (
            "backup_all_destinations_failed"
            if str(exc) == "backup_all_destinations_failed"
            else "backup_archive_build_failed"
        )
        backup_runs.finish_run(selected.run_id, error_code=reason)
        if isinstance(exc, Exception) and reason == "backup_all_destinations_failed":
            raise backup_runs.BackupRunError(reason, selected.run_id) from exc
        raise
    meta.run_id = selected.run_id
    meta.outcome = backup_runs.finish_run(selected.run_id)
    meta.destination_results = backup_runs.run_detail(selected.run_id)["destinations"]
    return meta


def _create_selected_backup(
    selected,
    *,
    backup_id,
    timestamp,
    archive_name,
    trigger,
    capacity_claim=None,
    progress: BackupProgress | None = None,
):
    from app.modules.backups.backup_replication import prepare_destinations

    target, remote_destinations = prepare_destinations(selected)
    ts = timestamp.isoformat()
    archive_path = Path(selected.local_directory) / archive_name
    backend_name = settings.storage_backend

    written_files = 0
    if progress is not None:
        progress(BackupStage.SNAPSHOTTING)
    from app.modules.analytics.telemetry_archive import ARTIFACT, export_ledger

    with (
        snapshot.sqlite_snapshot_file() as db_snapshot,
        tempfile.TemporaryDirectory(
            prefix=".printstash-ledger-", dir=settings.backup_dir
        ) as ledger_dir,
    ):
        ledger_path = Path(ledger_dir) / ARTIFACT
        ledger = export_ledger(ledger_path)
        censused_sizes = dict(_find_snapshot_blobs(db_snapshot))
        file_entries = _manifest_blobs(db_snapshot)
        if progress is not None:
            progress(
                BackupStage.ARCHIVING,
                processed=0,
                total=len(file_entries),
            )
        for entry in file_entries:
            key = str(entry["key"])
            if key in censused_sizes and int(entry["size"]) != censused_sizes[key]:
                logger.error("backup %s failed while streaming owned blobs", backup_id)
                raise RuntimeError("backup_blob_size_changed")
        total_size = db_snapshot.stat().st_size + sum(
            int(entry["size"]) for entry in file_entries
        )
        if ledger is not None:
            total_size += ledger_path.stat().st_size
        if capacity_claim is not None:
            capacity_claim.renew(
                capacity_estimates.backup_create(
                    total_size, Path(selected.local_directory)
                )
            )
        manifest_namespaces = sorted(
            {str(entry["namespace"]) for entry in file_entries}
        )
        from app.modules.storage.migration_identity import namespace_ref

        manifest = {
            "version": archive_format.MANIFEST_VERSION,
            "created_at": ts,
            "app_version": settings.app_version,
            "storage_backend": backend_name,
            "vault_target_ref": namespace_ref(get_backend())
            if get_backend().storage_target is not None
            else None,
            "provider_id": str(
                getattr(get_backend(), "provider_id", get_backend().backend_name)
            ),
            "transport": str(
                getattr(get_backend(), "transport", get_backend().backend_name)
            ),
            "namespace": (
                manifest_namespaces[0] if len(manifest_namespaces) == 1 else None
            ),
            "namespaces": manifest_namespaces,
            "file_count": len(file_entries),
            "total_size_bytes": total_size,
            "database": {
                "size": db_snapshot.stat().st_size,
                "sha256": archive_format.sha256_path(db_snapshot),
            },
            "files": file_entries,
        }
        if ledger is not None:
            manifest["analytics_telemetry"] = ledger
        manifest_bytes = json.dumps(manifest, indent=2).encode("utf-8")

        settings.backup_dir.mkdir(parents=True, exist_ok=True)
        fd, raw_archive_temp = tempfile.mkstemp(
            prefix=".printstash-backup-build-", dir=settings.backup_dir
        )
        archive_temp = Path(raw_archive_temp)
        last_reported_at = time.monotonic()
        try:
            with os.fdopen(fd, "wb") as archive_file:
                with gzip.GzipFile(fileobj=archive_file, mode="wb") as gz:
                    with tarfile.open(fileobj=gz, mode="w|") as tar:
                        man_info = tarfile.TarInfo(name="manifest.json")
                        man_info.size = len(manifest_bytes)
                        tar.addfile(man_info, io.BytesIO(manifest_bytes))

                        # tarfile streams this file; the database is never loaded
                        # as one in-memory bytes object.
                        tar.add(db_snapshot, arcname="db.sqlite3", recursive=False)
                        if ledger is not None:
                            tar.add(ledger_path, arcname=ARTIFACT, recursive=False)

                        for entry in file_entries:
                            key = str(entry["key"])
                            arc = str(entry["member"])
                            written = _add_file_to_tar(tar, key, arc)
                            expected = int(entry["size"])
                            if written != expected:
                                raise RuntimeError("backup_blob_size_changed")
                            written_files += 1
                            if progress is not None:
                                now = time.monotonic()
                                if now - last_reported_at >= 1 or written_files == len(
                                    file_entries
                                ):
                                    progress(
                                        BackupStage.ARCHIVING,
                                        processed=written_files,
                                        total=len(file_entries),
                                    )
                                    last_reported_at = now
            if progress is not None:
                progress(BackupStage.VERIFYING)
            archive_format.validate_created_archive(archive_temp)
        except Exception:
            archive_temp.unlink(missing_ok=True)
            logger.exception("backup %s failed while streaming owned blobs", backup_id)
            raise

    final_size = archive_temp.stat().st_size
    archive_sha256 = archive_format.sha256_path(archive_temp)
    from app.modules.backups import backup_replication, backup_runs

    backup_runs.archive_ready(
        selected.run_id,
        digest=archive_sha256,
        size=final_size,
        file_count=len(file_entries),
    )
    try:
        if progress is not None:
            progress(BackupStage.PUBLISHING)
        created_sources = backup_replication.publish_archive(
            selected,
            archive_temp=archive_temp,
            archive_path=archive_path,
            archive_name=archive_name,
            backup_id=backup_id,
            ts=ts,
            backend_name=backend_name,
            file_count=len(file_entries),
            written_files=written_files,
            final_size=final_size,
            archive_sha256=archive_sha256,
            target=target,
            remote_destinations=remote_destinations,
            progress=progress,
        )
    finally:
        archive_temp.unlink(missing_ok=True)

    archive_temp.unlink(missing_ok=True)
    if not created_sources:
        raise RuntimeError("backup_all_destinations_failed")

    # Destination ledger rows were committed immediately after each
    # publication. Keep this audit transaction separate from ownership state.
    with get_session_factory().session() as session:
        audit.record(
            session,
            action="backup.create",
            resource_type="backup",
            diff={
                "backup_id": backup_id,
                "size_bytes": final_size,
                "file_count": written_files,
                "trigger": trigger.value,
                "locations": [source.location for source in created_sources],
            },
        )
        session.commit()

    return created_sources[0]


def _find_blobs(session: Session | None = None) -> list[tuple[str, int]]:
    """Return ``(key, size_bytes)`` for every irreplaceable vault-owned blob.

    One ``stat_size`` per key doubles as the existence check (it raises when the
    key is gone), and surfacing the size lets ``create_backup`` build the
    manifest *before* streaming the file bodies. Linked external Artifacts are
    indexed by the vault but user-owned, so their paths must never be read into
    a backup archive.

    A backup cannot be called complete if a DB-owned blob is absent or
    unreadable, so that raises instead of silently shrinking the archive.
    """
    if session is None:
        with get_session_factory().session() as owned_session:
            return _find_blobs(owned_session)

    owned = ownership_snapshot(session, discover=False)
    keys = sorted({blob.key for blob in [*owned.primary, *owned.embedded]})
    backend = get_backend()
    out: list[tuple[str, int]] = []
    for key in keys:
        archive_format.require_restorable_key(key)
        out.append((key, backend.stat_size(key)))
    return out


def _find_snapshot_blobs(snapshot_path: Path) -> list[tuple[str, int]]:
    """Read blob ownership from the same DB snapshot archived in the backup."""
    engine = create_engine(f"sqlite:///{snapshot_path}")
    try:
        with Session(engine) as session:
            return _find_blobs(session)
    finally:
        engine.dispose()


def _manifest_blobs(snapshot_path: Path) -> list[dict[str, str | int]]:
    """Build v3 evidence from the same DB snapshot archived in the backup.

    Every entry of the snapshot's ``derived`` group is a rebuildable projection,
    including immutable thumbnail generations and the superseded compatibility
    address, so one that is gone is left out. Classify by ownership group instead
    of maintaining a second list of resource-type strings that drifts when a
    derivative is added. A key also claimed by a primary/embedded resource
    remains mandatory.

    ``provider`` is retained for v2 readers. The explicit provider/transport pair
    is the v3 identity and prevents a generic backend name from hiding a changed
    remote configuration.
    """
    engine = create_engine(f"sqlite:///{snapshot_path}")
    try:
        with Session(engine) as session:
            owned = ownership_snapshot(session, discover=False)
            external_keys = {blob.key for blob in owned.external}
            required_keys = {blob.key for blob in [*owned.primary, *owned.embedded]}
            rebuildable_keys = {
                blob.key for blob in owned.derived if blob.key not in required_keys
            }
            blobs = [
                *[blob for blob in owned.primary if blob.key not in external_keys],
                *owned.derived,
                *owned.embedded,
            ]
            backend = get_backend()
            provider_id = str(getattr(backend, "provider_id", backend.backend_name))
            transport = str(getattr(backend, "transport", backend.backend_name))
            entries: list[dict[str, str | int]] = []
            seen: set[str] = set()
            for blob in blobs:
                if blob.key in seen:
                    continue
                seen.add(blob.key)
                archive_format.require_restorable_key(blob.key)
                try:
                    size = backend.stat_size(blob.key)
                except FileNotFoundError:
                    if blob.key not in rebuildable_keys:
                        raise
                    continue
                digest = hashlib.sha256()
                for chunk in backend.stream_chunks(blob.key):
                    digest.update(chunk)
                namespace = backend.namespace_for(blob.key)
                member = f"files/{len(entries):08d}-{Path(blob.key).name}"
                entries.append(
                    {
                        "member": member,
                        "arc": member,
                        "key": blob.key,
                        "provider": backend.backend_name,
                        "provider_id": provider_id,
                        "transport": transport,
                        "namespace": namespace,
                        "size": size,
                        "sha256": digest.hexdigest(),
                    }
                )
            return entries
    finally:
        engine.dispose()


def _add_file_to_tar(tar: tarfile.TarFile, key: str, arcname: str) -> int:
    """Archive one stored file and return its size.

    ``local_path()`` yields the real file locally, or a self-cleaning temp
    download for remote backends, so nothing here branches on backend type.
    """
    with get_backend().local_path(key) as path:
        tar.add(str(path), arcname=arcname)
        return path.stat().st_size
