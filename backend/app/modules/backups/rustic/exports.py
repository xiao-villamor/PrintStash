"""Private exports of repository snapshots, proved by a receipt beside the bytes.

They live outside the ownership ledger, so a database swap cannot lose them and no
backup listing, retention rule or migration proof can mistake one for a backup.
"""

from __future__ import annotations

import fcntl
import os
import re
import shutil
import stat
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.config import settings
from app.core.logging import get_logger
from app.core.time import utcnow
from app.modules.backups.backup import archive_format, recovery
from app.modules.backups.backup.archive_names import new_archive_name
from app.modules.backups.rustic.cli import RusticError
from app.modules.storage.storage_backend.io import fsync_directory
from app.runtime.maintenance import RestoreConflictError, restore_in_progress

logger = get_logger(__name__)

EXPORT_LIFETIME = timedelta(hours=24)
DOWNLOAD_LEASE = timedelta(hours=6)

_NAMESPACE = ".rustic-exports"
_ARCHIVE = "archive.tar.gz"
_RECEIPT = "receipt.json"
_SOURCE_PREFIX = "rustic-export:"
_EXPORT_ID = re.compile(r"[0-9a-f]{32}")

_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class RecoveryExport(BaseModel):
    """What the receipt of one complete, verified export says."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1] = 1
    id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    backup_id: Annotated[str, Field(pattern=r"^[0-9a-f]{12}$")]
    snapshot_id: _Digest
    manifest_sha256: _Digest
    captured_at: datetime
    archive_sha256: _Digest
    size_bytes: Annotated[int, Field(gt=0)]
    expires_at: datetime
    downloads_until: datetime | None = None

    @property
    def filename(self) -> str:
        return new_archive_name(self.backup_id, self.captured_at)

    @property
    def source_ref(self) -> str:
        return f"{_SOURCE_PREFIX}{self.id}"

    @property
    def path(self) -> Path:
        return _directory(self.id) / _ARCHIVE

    def expired(self, now: datetime) -> bool:
        return now >= self.expires_at

    def downloading(self, now: datetime) -> bool:
        return self.downloads_until is not None and now < self.downloads_until


@dataclass(frozen=True)
class OfferedExport:
    """An export that can be restored now, or whose restore stopped halfway."""

    export: RecoveryExport
    interrupted: bool


@dataclass
class ExportWorkspace:
    """A private directory that is removed unless its export is published."""

    id: str
    archive: Path
    _published: bool = field(default=False, init=False)

    @property
    def published(self) -> bool:
        return self._published

    def publish(
        self, *, snapshot_id: str, manifest_sha256: str, captured_at: datetime
    ) -> RecoveryExport:
        """Make the bytes durable, and only then write the receipt that offers them."""
        self.archive.chmod(0o600)
        _fsync_file(self.archive)
        export = RecoveryExport(
            id=self.id,
            backup_id=uuid4().hex[:12],
            snapshot_id=snapshot_id,
            manifest_sha256=manifest_sha256,
            captured_at=captured_at,
            archive_sha256=archive_format.sha256_path(self.archive),
            size_bytes=self.archive.stat().st_size,
            expires_at=utcnow() + EXPORT_LIFETIME,
        )
        _write_receipt(export)
        fsync_directory(self.archive.parent.parent)
        self._published = True
        return export


@contextmanager
def workspace() -> Generator[ExportWorkspace]:
    export_id = uuid4().hex
    directory = _namespace() / export_id
    directory.mkdir(mode=0o700)
    prepared = ExportWorkspace(export_id, directory / _ARCHIVE)
    try:
        yield prepared
    finally:
        if not prepared.published:
            shutil.rmtree(directory)


def load(export_id: str) -> RecoveryExport:
    """Read a published export, or refuse an id that names none."""
    if _EXPORT_ID.fullmatch(export_id) is None:
        raise RusticError("rustic_export_not_found")
    export = _read_receipt(export_id)
    if export is None:
        raise RusticError("rustic_export_not_found")
    return export


def offered() -> list[OfferedExport]:
    """The exports a restore would accept now, the last prepared first.

    While a restore is unresolved nothing but its own export can be restored, so
    only that one is offered, even past its expiry.
    """
    if not (settings.backup_dir / _NAMESPACE).is_dir():
        return []
    if restore_in_progress():
        backup_id = recovery.unresolved_restore_backup_id()
        pinned = None if backup_id is None else _named_by_journal(backup_id)
        return [] if pinned is None else [OfferedExport(pinned, interrupted=True)]
    now = utcnow()
    ready = [
        export
        for export in map(_read_receipt, _export_ids())
        if export is not None and not export.expired(now) and _has_recorded_size(export)
    ]
    ready.sort(key=lambda export: (export.expires_at, export.id), reverse=True)
    return [OfferedExport(export, interrupted=False) for export in ready]


def lease_download(export_id: str) -> RecoveryExport:
    """Keep an export readable for as long as one download may take."""
    if not (settings.backup_dir / _NAMESPACE).is_dir():
        raise RusticError("rustic_export_not_found")
    with _locked():
        export = load(export_id)
        now = utcnow()
        if export.expired(now):
            raise RusticError("rustic_export_expired")
        if not _has_recorded_size(export):
            raise RusticError("rustic_export_changed")
        leased = export.model_copy(update={"downloads_until": now + DOWNLOAD_LEASE})
        _write_receipt(leased)
        return leased


def find_restorable(
    backup_id: str, *, source_ref: str | None, resuming: bool
) -> RecoveryExport | None:
    """Resolve the export a restore names, or ``None`` when it names a backup.

    An interrupted restore can be resumed by its backup id alone: the receipts are
    all that a restarted process has. Its export stays valid past its expiry.
    """
    if source_ref is None:
        return _named_by_journal(backup_id) if resuming else None
    if not source_ref.startswith(_SOURCE_PREFIX):
        return None
    export_id = source_ref.removeprefix(_SOURCE_PREFIX)
    export = _read_receipt(export_id) if _EXPORT_ID.fullmatch(export_id) else None
    if (
        export is None
        or export.backup_id != backup_id
        or (export.expired(utcnow()) and not resuming)
    ):
        raise FileNotFoundError(f"backup {backup_id} not found")
    return export


def require_unchanged(export: RecoveryExport) -> Path:
    """Return the archive, having proved that it holds the verified bytes."""
    if (
        not _has_recorded_size(export)
        or archive_format.sha256_path(export.path) != export.archive_sha256
    ):
        raise RestoreConflictError("rustic_export_changed")
    return export.path


def release(export: RecoveryExport) -> None:
    """Withdraw an export whose restore finished; downloads may still end.

    The restore is already done, so a failure here is logged and expiry repeats it.
    """
    try:
        with _locked():
            current = _read_receipt(export.id)
            if current is None:
                return
            now = utcnow()
            withdrawn = current.model_copy(
                update={"expires_at": min(current.expires_at, now)}
            )
            _write_receipt(withdrawn)
            _reap([withdrawn.id], now)
    except OSError:
        logger.exception("a restored snapshot export could not be removed")


def reap() -> None:
    """Remove expired exports, and what an interrupted write left behind.

    The caller excludes preparations and restores, so a directory without a receipt
    belongs to no live operation. A failure is logged and the next call repeats it,
    because no other work depends on this one.
    """
    if not (settings.backup_dir / _NAMESPACE).is_dir():
        return
    try:
        with _locked():
            _reap(_export_ids(), utcnow())
    except OSError:
        logger.exception("expired snapshot exports could not be removed")


def _reap(export_ids: list[str], now: datetime) -> None:
    """Delete only what no restore can still need.

    A journal whose removal is not on disk may return after a power cut and ask for
    the same bytes, so the directory is synced before any export goes. The caller
    holds the receipt lock, so a staged receipt belongs to a writer that died.
    """
    if recovery.restore_journal_pending():
        return
    fsync_directory(settings.backup_dir)
    for export_id in export_ids:
        try:
            export = _read_receipt(export_id)
            if export is None or (export.expired(now) and not export.downloading(now)):
                shutil.rmtree(_directory(export_id))
            else:
                _discard_staged_receipts(export_id)
        except OSError:
            logger.exception("a snapshot export could not be cleaned up")


def _discard_staged_receipts(export_id: str) -> None:
    for staged in _directory(export_id).glob(f".{_RECEIPT}.*"):
        staged.unlink()


def _named_by_journal(backup_id: str) -> RecoveryExport | None:
    if not (settings.backup_dir / _NAMESPACE).is_dir():
        return None
    return next(
        (
            export
            for export in map(_read_receipt, _export_ids())
            if export is not None and export.backup_id == backup_id
        ),
        None,
    )


def _namespace() -> Path:
    root = settings.backup_dir / _NAMESPACE
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    root.mkdir(mode=0o700, exist_ok=True)
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise RusticError("rustic_export_location_unsafe")
    root.chmod(0o700)
    return root


def _directory(export_id: str) -> Path:
    return settings.backup_dir / _NAMESPACE / export_id


def _export_ids() -> list[str]:
    with os.scandir(_namespace()) as entries:
        return sorted(
            entry.name
            for entry in entries
            if _EXPORT_ID.fullmatch(entry.name) and entry.is_dir(follow_symlinks=False)
        )


@contextmanager
def _locked() -> Generator[None]:
    """Order receipt changes across processes; the lock dies with its holder."""
    root = settings.backup_dir / _NAMESPACE
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except NotADirectoryError as exc:
        raise RusticError("rustic_export_location_unsafe") from exc
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _read_receipt(export_id: str) -> RecoveryExport | None:
    try:
        content = (_directory(export_id) / _RECEIPT).read_bytes()
        export = RecoveryExport.model_validate_json(content)
    except FileNotFoundError, NotADirectoryError, ValidationError:
        return None
    return export if export.id == export_id else None


def _write_receipt(export: RecoveryExport) -> None:
    directory = _directory(export.id)
    staged = directory / f".{_RECEIPT}.{uuid4().hex}"
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as receipt:
        receipt.write(export.model_dump_json().encode("utf-8"))
        receipt.flush()
        os.fsync(receipt.fileno())
    staged.replace(directory / _RECEIPT)
    fsync_directory(directory)


def _has_recorded_size(export: RecoveryExport) -> bool:
    try:
        info = export.path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size == export.size_bytes


def _fsync_file(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
