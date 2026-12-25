"""Validated restoration staging before database replacement."""

from __future__ import annotations

import shutil
import tarfile
from dataclasses import dataclass
from pathlib import Path

from app.core.logging import get_logger
from app.modules.backups.backup import archive_format, snapshot
from app.modules.storage.storage_backend.runtime import get_backend

logger = get_logger(__name__)

RESTORE_STAGING_PREFIX = ".printstash-restore-"


@dataclass(frozen=True)
class StagedBlob:
    """One archived file, extracted and hashed, with where it goes back to."""

    key: str
    path: Path
    size: int
    sha256: str
    namespace: str


def stage_restore_archive(
    archive_path: Path, staging_dir: Path
) -> tuple[Path, list[StagedBlob], Path | None]:
    """Extract a validated database, blobs and ledger into private staging files.

    The ledger is ``None`` when the archive has none.
    """
    from app.modules.analytics.telemetry_archive import ARTIFACT, validate_ledger

    database_path = staging_dir / "db.sqlite3"
    staged_blobs: list[StagedBlob] = []
    ledger: Path | None = None
    with tarfile.open(archive_path, mode="r:gz") as tar:
        contents = archive_format.read_restorable_archive(tar)
        arc_to_key = contents.storage_keys()
        db_member = contents.open_database()
        if db_member is None:
            raise RuntimeError("backup_member_missing:db.sqlite3")
        with database_path.open("wb") as destination:
            shutil.copyfileobj(db_member, destination)
        database = contents.database
        if (
            database is not None
            and archive_format.sha256_path(database_path) != database.sha256
        ):
            raise RuntimeError("backup_member_hash_mismatch")
        snapshot.validate_sqlite_snapshot(database_path)

        if contents.telemetry is not None:
            member, metadata = contents.telemetry
            source = tar.extractfile(member)
            if source is None:
                raise RuntimeError("backup_telemetry_invalid")
            ledger = staging_dir / ARTIFACT
            with source, ledger.open("wb") as target:
                shutil.copyfileobj(source, target)
            if archive_format.sha256_path(ledger) != metadata["sha256"]:
                raise RuntimeError("backup_telemetry_invalid")
            with ledger.open("rb") as rows:
                validate_ledger(rows, metadata["rows"])

        for member in contents.members:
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
            entry = contents.entries.get(member.name)
            digest = archive_format.sha256_path(staged_path)
            if entry is not None and isinstance(entry.get("size"), int):
                if member.size != int(entry["size"]):
                    raise RuntimeError("backup_member_size_mismatch")
                expected_sha = entry.get("sha256")
                if isinstance(expected_sha, str):
                    if digest != expected_sha:
                        raise RuntimeError("backup_member_hash_mismatch")
            staged_blobs.append(
                StagedBlob(
                    key=key,
                    path=staged_path,
                    size=member.size,
                    sha256=digest,
                    namespace=get_backend().namespace_for(key),
                )
            )
    return database_path, staged_blobs, ledger
