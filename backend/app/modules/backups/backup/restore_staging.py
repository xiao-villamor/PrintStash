"""Validated restoration staging before database replacement."""

from __future__ import annotations

import shutil
import tarfile
from pathlib import Path

import app.modules.backups.backup.archive_format as _archive_format_module
import app.modules.backups.backup.contracts as _contracts_module
import app.modules.backups.backup.snapshot as _snapshot_module
from app.core.logging import get_logger
from app.modules.storage.storage_backend.runtime import get_backend

logger = get_logger(__name__)


def _stage_restore_archive(
    archive_path: Path, staging_dir: Path
) -> tuple[Path, list[_contracts_module._StagedBlob], Path | None]:
    """Extract a validated database, blobs and ledger into private staging files.

    The ledger is ``None`` when the archive has none.
    """
    from app.modules.analytics.telemetry_archive import ARTIFACT, validate_ledger

    database_path = staging_dir / "db.sqlite3"
    staged_blobs: list[_contracts_module._StagedBlob] = []
    ledger: Path | None = None
    with tarfile.open(archive_path, mode="r:gz") as tar:
        manifest, manifest_entries, telemetry = (
            _archive_format_module._read_restore_archive(tar)
        )
        members = tar.getmembers()
        arc_to_key = _archive_format_module._restore_key_map(tar)
        db_member = (
            tar.extractfile("db.sqlite3")
            if _archive_format_module._has_member(tar, "db.sqlite3")
            else None
        )
        if db_member is None:
            raise RuntimeError("backup_member_missing:db.sqlite3")
        with database_path.open("wb") as destination:
            shutil.copyfileobj(db_member, destination)
        database = _archive_format_module._database_evidence(manifest)
        if (
            database is not None
            and _archive_format_module._sha256_path(database_path) != database.sha256
        ):
            raise RuntimeError("backup_member_hash_mismatch")
        _snapshot_module._validate_sqlite_snapshot(database_path)

        if telemetry is not None:
            member, metadata = telemetry
            source = tar.extractfile(member)
            if source is None:
                raise RuntimeError("backup_telemetry_invalid")
            ledger = staging_dir / ARTIFACT
            with source, ledger.open("wb") as target:
                shutil.copyfileobj(source, target)
            if _archive_format_module._sha256_path(ledger) != metadata["sha256"]:
                raise RuntimeError("backup_telemetry_invalid")
            with ledger.open("rb") as rows:
                validate_ledger(rows, metadata["rows"])

        for member in members:
            if not member.name.startswith("files/") or member.name == "files/":
                continue
            source = tar.extractfile(member)
            if source is None:
                continue
            key = arc_to_key.get(member.name, member.name[len("files/") :])
            staged_path = staging_dir / f"blob-{len(staged_blobs):08d}"
            with staged_path.open("wb") as destination:
                shutil.copyfileobj(source, destination)
            if staged_path.stat().st_size != member.size:
                raise RuntimeError("backup_member_size_mismatch")
            entry = manifest_entries.get(member.name)
            digest = _archive_format_module._sha256_path(staged_path)
            if entry is not None and isinstance(entry.get("size"), int):
                if member.size != int(entry["size"]):
                    raise RuntimeError("backup_member_size_mismatch")
                expected_sha = entry.get("sha256")
                if isinstance(expected_sha, str):
                    if digest != expected_sha:
                        raise RuntimeError("backup_member_hash_mismatch")
            staged_blobs.append(
                _contracts_module._StagedBlob(
                    key=key,
                    path=staged_path,
                    size=member.size,
                    sha256=digest,
                    namespace=get_backend().namespace_for(key),
                )
            )
    return database_path, staged_blobs, ledger
