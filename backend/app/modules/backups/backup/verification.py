"""Archive integrity verification and verification metadata."""

from __future__ import annotations

import gzip
import hashlib
import io
import shutil
import tarfile
import tempfile
from collections.abc import Callable
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError
from sqlmodel import select

import app.modules.backups.backup.archive_format as _archive_format_module
import app.modules.backups.backup.caches as _caches_module
import app.modules.backups.backup.catalogue as _catalogue_module
import app.modules.backups.backup.contracts as _contracts_module
import app.modules.backups.backup.downloads as _downloads_module
import app.modules.backups.backup.snapshot as _snapshot_module
import app.modules.backups.backup.targets as _targets_module
import app.modules.backups.backup_destination as _backup_destination_module
from app.core.errors import ErrorKind, OperationError
from app.core.logging import get_logger
from app.db.models import (
    OwnedStorageObject,
    StorageObjectState,
)
from app.db.session import get_session_factory
from app.modules.administration import audit
from app.modules.storage.storage_backend.local import LocalStorageBackend
from app.modules.storage.storage_ownership import provider_ref_for_backend

logger = get_logger(__name__)

_DIGEST_MISMATCH = "backup_digest_mismatch"
_CHANGED_DOWNLOADS = {
    "backup_download_digest_mismatch",
    "backup_download_size_mismatch",
}


_SOURCE_FAILURES = (
    OSError,
    BotoCoreError,
    ClientError,
    _backup_destination_module.BackupDestinationError,
    _contracts_module.BackupDownloadError,
    _contracts_module.BackupOwnershipError,
    _contracts_module._BackupConfigUnstableError,
)


class _ProgressReader(io.BufferedReader):
    """Cooperative bounded read hook for scheduled verification."""

    def __init__(self, path: Path, progress: Callable[[int], None]) -> None:
        super().__init__(path.open("rb"))
        self.progress = progress

    def read(self, size: int = -1) -> bytes:
        self.progress(0)
        data = super().read(size)
        self.progress(len(data))
        return data


def _receipt_sha256(archive: Path) -> str | None:
    """The digest recorded when this installation took ownership of an archive."""
    with get_session_factory().session() as session:
        rows = session.exec(
            select(OwnedStorageObject).where(
                OwnedStorageObject.backend == "local",
                OwnedStorageObject.key == str(archive),
                OwnedStorageObject.object_kind.in_(  # type: ignore[union-attr]
                    ("backup", "backup-legacy")
                ),
                OwnedStorageObject.state == StorageObjectState.COMMITTED,
            )
        ).all()
        backend = LocalStorageBackend()
        return next(
            (
                row.sha256
                for row in rows
                if row.provider_ref
                == provider_ref_for_backend(backend, namespace=row.namespace)
            ),
            None,
        )


def _fetched_archive(backup_id: str, source_ref: str | None) -> Path:
    """Fetch the named backup, or report that its source cannot be read.

    ``source_ref`` is only passed on when a caller chose between copies, so the
    lookup stays replaceable by a one-argument callable.
    """
    try:
        return (
            _catalogue_module.get_backup_archive_path(backup_id)
            if source_ref is None
            else _catalogue_module.get_backup_archive_path(
                backup_id, source_ref=source_ref
            )
        )
    except FileNotFoundError:
        raise
    except _SOURCE_FAILURES as exc:
        logger.warning("backup %s could not be fetched", backup_id, exc_info=exc)
        raise OperationError(
            "backup_source_unavailable", kind=ErrorKind.UNAVAILABLE
        ) from exc


def verify_backup(
    backup_id: str,
    *,
    source_ref: str | None = None,
    archive_path: Path | None = None,
    receipt_sha256: str | None = None,
    record_audit: bool = True,
    progress: Callable[[int], None] | None = None,
    allocate: Callable[[int], None] | None = None,
) -> _contracts_module.BackupVerification:
    """Decide whether an archive is whole, self-consistent and the one we own.

    ``receipt_sha256`` is the digest of the exact receipt being verified; without
    it, the receipt this installation holds for the archive's path applies. A
    source that cannot be read raises ``OSError`` to a caller that named the
    file, and ``backup_source_unavailable`` to one that named the backup. The
    gzip layer is opened here because ``tarfile`` reports a failed first read of
    the disk as "not a gzip file".
    """
    explicit_archive = archive_path is not None
    archive = archive_path or _fetched_archive(backup_id, source_ref)
    findings: list[dict[str, str | int]] = []
    manifest: dict | None = None
    members: list[tarfile.TarInfo] = []
    receipt_sha256 = receipt_sha256 or _receipt_sha256(archive)
    digest: str | None = None
    try:
        with (
            (
                _ProgressReader(archive, progress) if progress else archive.open("rb")
            ) as archive_stream,
            gzip.GzipFile(fileobj=archive_stream, mode="rb") as container,
            tarfile.open(fileobj=container, mode="r:") as tar,
        ):
            members = _archive_format_module._whole_archive_members(tar)
            for member in members:
                if _archive_format_module._unsafe_member(member):
                    findings.append(
                        {"code": "backup_manifest_invalid", "member": member.name[:255]}
                    )
            manifest = _archive_format_module._load_manifest(tar)
            if manifest is None:
                findings.append(
                    {"code": "backup_manifest_invalid", "member": "manifest.json"}
                )
            if sum(member.name == "db.sqlite3" for member in members) != 1:
                findings.append(
                    {"code": "backup_member_missing", "member": "db.sqlite3"}
                )
            else:
                db_member = next(
                    member for member in members if member.name == "db.sqlite3"
                )
                if not db_member.isfile():
                    findings.append(
                        {"code": "backup_manifest_invalid", "member": "db.sqlite3"}
                    )
                else:
                    if allocate is not None:
                        allocate(db_member.size)
                    with tempfile.TemporaryDirectory(
                        prefix=".printstash-verify-db-"
                    ) as scratch:
                        db_path = Path(scratch) / "db.sqlite3"
                        stream = tar.extractfile(db_member)
                        if stream is None:
                            raise RuntimeError("backup_member_missing:db.sqlite3")
                        with db_path.open("wb") as destination:
                            shutil.copyfileobj(stream, destination)
                        if manifest is not None:
                            findings.extend(_database_findings(db_path, manifest))
                        try:
                            _snapshot_module._validate_sqlite_snapshot(db_path)
                        except Exception:
                            findings.append(
                                {
                                    "code": "backup_manifest_invalid",
                                    "member": "db.sqlite3",
                                }
                            )
            if manifest is not None:
                structure = _archive_format_module._manifest_structure(manifest)
                findings.extend(
                    {"code": "backup_manifest_invalid", "member": defect.member[:255]}
                    for defect in structure.defects
                )
                try:
                    _archive_format_module._verify_telemetry_member(tar, manifest)
                except RuntimeError:
                    findings.append({"code": "backup_telemetry_invalid"})
                findings.extend(_member_findings(tar, members, structure))
            if receipt_sha256 is not None or not explicit_archive:
                archive_stream.seek(0)
                digest = _archive_format_module._sha256_stream(archive_stream)
            if receipt_sha256 is not None and digest != receipt_sha256:
                findings.append({"code": _DIGEST_MISMATCH, "member": "archive"})
    except _archive_format_module._CORRUPTION:
        findings.append({"code": "backup_manifest_invalid", "member": "archive"})
    except OSError as exc:
        if explicit_archive:
            raise
        _caches_module.cleanup_backup_cache(archive)
        if isinstance(exc, FileNotFoundError):
            raise
        raise OperationError(
            "backup_source_unavailable", kind=ErrorKind.UNAVAILABLE
        ) from exc

    manifest_version = str(manifest.get("version")) if manifest else None
    app_compatible = manifest_version in _contracts_module._SUPPORTED_MANIFEST_VERSIONS
    result = _contracts_module.BackupVerification(
        backup_id=backup_id,
        valid=not findings,
        app_compatible=app_compatible,
        manifest_version=manifest_version,
        checked_members=len(members),
        findings=findings,
    )
    if not explicit_archive:
        if result.valid and result.app_compatible:
            assert digest is not None
            from app.modules.backups.backup_runs import record_verification

            record_verification(
                backup_id=backup_id,
                source_ref=source_ref,
                archive_path=archive,
                digest=digest,
            )
        _caches_module.cleanup_backup_cache(archive)
    if record_audit:
        with get_session_factory().session() as session:
            audit.record(
                session,
                action="backup.verify",
                resource_type="backup",
                diff={
                    "backup_id": backup_id,
                    "valid": result.valid,
                    "findings": len(findings),
                },
            )
    return result


def _database_findings(path: Path, manifest: dict) -> list[dict[str, str | int]]:
    """Compare the extracted database with what its manifest declares."""
    declared = _archive_format_module._database_evidence(manifest)
    if declared is None:
        return []
    size = path.stat().st_size
    if size != declared.size:
        return [
            {
                "code": "backup_member_size_mismatch",
                "member": "db.sqlite3",
                "expected_size": declared.size,
                "actual_size": size,
            }
        ]
    if _archive_format_module._sha256_path(path) != declared.sha256:
        return [{"code": "backup_member_hash_mismatch", "member": "db.sqlite3"}]
    return []


def _member_findings(
    tar: tarfile.TarFile,
    members: list[tarfile.TarInfo],
    structure: _archive_format_module._ManifestStructure,
) -> list[dict[str, str | int]]:
    """Compare the archived bytes with what a manifest declares about them."""
    findings: list[dict[str, str | int]] = []
    by_name: dict[str, list[tarfile.TarInfo]] = {}
    for member in members:
        by_name.setdefault(member.name, []).append(member)
    defective = {defect.member for defect in structure.defects}
    for name, entry in structure.entries.items():
        matches = by_name.get(name, [])
        if len(matches) != 1 or not matches[0].isfile():
            findings.append({"code": "backup_member_missing", "member": name[:255]})
            continue
        expected_size = entry.get("size")
        if isinstance(expected_size, int) and matches[0].size != expected_size:
            findings.append(
                {
                    "code": "backup_member_size_mismatch",
                    "member": name[:255],
                    "expected_size": expected_size,
                    "actual_size": matches[0].size,
                }
            )
        expected_sha = entry.get("sha256")
        if isinstance(expected_sha, str) and name not in defective:
            stream = tar.extractfile(matches[0])
            digest = hashlib.sha256()
            if stream is not None:
                while chunk := stream.read(1024 * 1024):
                    digest.update(chunk)
            if digest.hexdigest() != expected_sha:
                findings.append(
                    {"code": "backup_member_hash_mismatch", "member": name[:255]}
                )
    if structure.version in _archive_format_module._EVIDENCE_VERSIONS:
        archived_files = {
            member.name
            for member in members
            if member.isfile() and member.name.startswith("files/")
        }
        if archived_files != set(structure.entries) and "files" not in defective:
            findings.append({"code": "backup_manifest_invalid", "member": "files"})
        findings.extend(
            {"code": "backup_manifest_invalid", "member": name[:255]}
            for name in _archive_format_module._undeclared_members(
                members, structure.entries
            )
            if not name.startswith("files/")
        )
    return findings


def verify_backup_ownership(
    ownership_id: int,
    *,
    progress: Callable[[int], None] | None = None,
    allocate: Callable[[int], None] | None = None,
    fresh_remote: bool = False,
) -> _contracts_module.BackupOwnershipVerification:
    """Verify one exact committed backup receipt without discovery/listing.

    Audits must be able to report a missing or inaccessible replica.  Resolving
    a logical backup id through the discovery APIs can hide that replica (and
    can collapse same-id sources), so this seam starts from the durable ledger
    primary key and carries its exact locator through download and validation.
    """
    with get_session_factory().session() as session:
        row = session.get(OwnedStorageObject, ownership_id)
        if row is None or row.object_kind not in {"backup", "backup-legacy"}:
            return _contracts_module.BackupOwnershipVerification(
                ownership_id=ownership_id,
                status="missing",
                error="backup_ownership_not_found",
            )
        row = OwnedStorageObject.model_validate(row.model_dump())

    if row.state == StorageObjectState.BLOCKED:
        return _contracts_module.BackupOwnershipVerification(
            ownership_id=ownership_id,
            status="identity",
            error=row.last_error or "backup_ownership_blocked",
        )
    if row.state != StorageObjectState.COMMITTED:
        return _contracts_module.BackupOwnershipVerification(
            ownership_id=ownership_id,
            status="missing",
            error="backup_ownership_not_committed",
        )

    if row.backend == "local":
        location = "local"
    elif row.backend.startswith("backup-opendal-"):
        destination = _backup_destination_module.destination_for_ownership(row)
        if destination is None:
            return _contracts_module.BackupOwnershipVerification(
                ownership_id=ownership_id,
                status="identity",
                error="backup_storage_ownership_unverified",
            )
        location = destination.location
    else:
        location = "s3"
    try:
        backup_id = _targets_module._backup_id_from_archive_name(Path(row.key).name)
    except ValueError:
        backup_id = str(ownership_id)
    source_ref = _targets_module.source_reference(
        location=location,
        namespace=row.namespace,
        path=row.key,
        provider_ref=row.provider_ref,
    )
    meta = _contracts_module.BackupMeta(
        id=backup_id,
        created_at=row.created_at.isoformat(),
        size_bytes=row.size_bytes or 0,
        storage_backend=row.backend,
        file_count=0,
        app_version="unknown",
        path=row.key,
        location=location,
        archive_sha256=row.sha256,
        provider_ref=row.provider_ref,
        namespace=row.namespace,
        source_ref=source_ref,
    )
    cache_path: Path | None = None
    try:
        if location == "local":
            archive = Path(row.key)
        else:
            download_options = {}
            if progress is not None:
                download_options["progress"] = progress
            if fresh_remote:
                download_options["fresh_remote"] = True
            archive = _downloads_module._download_backup_to_local(
                meta, **download_options
            )
        if location != "local":
            cache_path = archive
        verify_options = {"archive_path": archive, "record_audit": False}
        if row.sha256 is not None:
            verify_options["receipt_sha256"] = row.sha256
        if progress is not None:
            verify_options["progress"] = progress
        if allocate is not None:
            verify_options["allocate"] = allocate
        result = verify_backup(backup_id, **verify_options)
    except FileNotFoundError as exc:
        return _contracts_module.BackupOwnershipVerification(
            ownership_id=ownership_id,
            status="missing",
            error=type(exc).__name__,
        )
    except _contracts_module.BackupOwnershipError as exc:
        message = str(exc)
        status: _contracts_module.BackupOwnershipVerificationStatus = (
            "digest" if "digest" in message or "hash" in message else "identity"
        )
        return _contracts_module.BackupOwnershipVerification(
            ownership_id=ownership_id,
            status=status,
            error=message,
        )
    except OSError as exc:
        return _contracts_module.BackupOwnershipVerification(
            ownership_id=ownership_id,
            status="inaccessible",
            error=type(exc).__name__,
        )
    except RuntimeError as exc:
        if str(exc) not in _CHANGED_DOWNLOADS:
            raise
        return _contracts_module.BackupOwnershipVerification(
            ownership_id=ownership_id, status="digest", error=str(exc)
        )
    finally:
        if cache_path is not None:
            _caches_module.cleanup_backup_cache(cache_path)

    status = "valid" if result.valid else "corrupt"
    if any(finding["code"] == _DIGEST_MISMATCH for finding in result.findings):
        status = "digest"
    return _contracts_module.BackupOwnershipVerification(
        ownership_id=ownership_id,
        status=status,
        verification=result,
    )
