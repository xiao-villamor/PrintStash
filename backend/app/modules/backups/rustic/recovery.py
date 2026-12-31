"""Recovery of repository snapshots through verified, private archive exports."""

from __future__ import annotations

import hashlib
import re
import tarfile
import tempfile
from pathlib import Path

from app.core.cancellation import checkpoint
from app.core.config import settings
from app.core.time import utcnow
from app.db.session import get_session_factory
from app.modules.backups.backup import archive_format, restore, verification
from app.modules.backups.rustic import exports
from app.modules.backups.rustic.cli import Repository, Rustic, RusticError
from app.modules.storage.capacity import CapacityManager, CapacityResource
from app.runtime.maintenance import exclusive_backup_operation, restore_in_progress

_SNAPSHOT_ID = re.compile(r"[0-9a-f]{64}")
_MEMBER_OVERHEAD_BYTES = 4096
_CONTAINER_OVERHEAD_BYTES = 1024**2
_STORAGE_REFUSALS = {
    "backup_storage_namespace_mismatch",
    "backup_restore_key_outside_storage",
}


def inspect_manifest(manifest: bytes, digest: str) -> int:
    """Judge whether this installation could restore a snapshot, from its manifest.

    Returns the bytes its members expand to. Nothing else has been downloaded yet,
    so a snapshot of another storage is refused before its export is paid for.
    """
    return _declared_contents(manifest, digest).expanded_bytes


@exclusive_backup_operation
def prepare_export(
    cli: Rustic,
    repo: Repository,
    snapshot_id: str,
    manifest_sha256: str,
    *,
    keep: bool,
) -> str | None:
    """Export a snapshot and prove every byte; ``keep`` offers it for recovery."""
    if _SNAPSHOT_ID.fullmatch(snapshot_id) is None:
        raise RusticError("rustic_snapshot_id_invalid")
    manifest = cli.manifest(repo, snapshot_id)
    declared = _declared_contents(manifest, manifest_sha256)
    archive_bound = _archive_bound(declared)
    with exports.workspace() as workspace:
        with CapacityManager(get_session_factory()).hold(
            f"rustic-export:{workspace.id}",
            _required_space(declared, archive_bound, keep=keep),
        ):
            cli.export(repo, snapshot_id, workspace.archive, archive_bound)
            _require_whole_export(workspace.archive, declared, manifest_sha256)
            if not keep:
                return None
            return workspace.publish(
                snapshot_id=snapshot_id,
                manifest_sha256=manifest_sha256,
                captured_at=declared.created_at,
            ).id


def offered_exports() -> list[exports.OfferedExport]:
    """What an administrator can restore now, or must finish restoring first."""
    return exports.offered()


def open_export(export_id: str) -> tuple[Path, str]:
    """Lease a prepared export for one download, under its standalone file name."""
    export = exports.lease_download(export_id)
    return export.path, export.filename


@exclusive_backup_operation
def restore_export(export_id: str) -> dict:
    """Restore a prepared export, or finish the restore that already began with it."""
    export = exports.load(export_id)
    if export.expired(utcnow()) and not restore_in_progress():
        raise RusticError("rustic_export_expired")
    return restore.restore_backup(export.backup_id, source_ref=export.source_ref)


@exclusive_backup_operation
def expire_exports() -> None:
    """Remove exports nobody can still need; an unresolved restore keeps them all."""
    exports.reap()


def _declared_contents(manifest: bytes, digest: str) -> archive_format.DeclaredContents:
    if hashlib.sha256(manifest).hexdigest() != digest:
        raise RusticError("rustic_manifest_mismatch")
    try:
        return archive_format.read_declared_contents(manifest)
    except RuntimeError as exc:
        raise RusticError(
            "rustic_storage_mismatch"
            if str(exc) in _STORAGE_REFUSALS
            else "rustic_manifest_invalid"
        ) from exc


def _archive_bound(declared: archive_format.DeclaredContents) -> int:
    """The largest archive these members can make when nothing compresses."""
    expanded = declared.expanded_bytes
    return (
        expanded
        + expanded // 1000
        + len(declared.members) * _MEMBER_OVERHEAD_BYTES
        + _CONTAINER_OVERHEAD_BYTES
    )


def _required_space(
    declared: archive_format.DeclaredContents, archive_bound: int, *, keep: bool
) -> list[CapacityResource]:
    resources = [
        CapacityResource.for_path(
            settings.backup_dir, archive_bound, role="snapshot export"
        ),
        CapacityResource.for_path(
            Path(tempfile.gettempdir()),
            declared.database_bytes,
            role="snapshot verification",
        ),
    ]
    if keep:
        resources.append(
            CapacityResource.for_path(
                settings.backup_dir, declared.expanded_bytes, role="snapshot recovery"
            )
        )
    return resources


def _require_whole_export(
    archive: Path, declared: archive_format.DeclaredContents, manifest_sha256: str
) -> None:
    """Admit an export only when it is exactly what its snapshot declared.

    Member sizes are compared before any member is read, so a hostile repository
    cannot make verification expand more than was reserved.
    """
    try:
        with tarfile.open(archive, mode="r:gz") as tar:
            archive_format.require_declared_members(tar, declared)
            archive_format.read_restorable_archive(tar)
            manifest = tar.extractfile("manifest.json")
            if (
                manifest is None
                or archive_format.sha256_stream(manifest) != manifest_sha256
            ):
                raise RusticError("rustic_export_invalid")
        judged = verification.verify_backup(
            archive.name,
            archive_path=archive,
            record_audit=False,
            progress=lambda _read: checkpoint(),
        )
    except (*archive_format.ARCHIVE_CORRUPTION, RuntimeError) as exc:
        raise RusticError("rustic_export_invalid") from exc
    except OSError as exc:
        raise RusticError("rustic_export_unreadable") from exc
    if not judged.valid:
        raise RusticError("rustic_export_invalid")
