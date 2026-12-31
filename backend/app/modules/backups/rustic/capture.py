"""A private, sealed copy of one recovery point for Rustic to read."""

from __future__ import annotations

import errno
import fcntl
import hashlib
import os
import shutil
import tempfile
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.core.config import settings
from app.core.logging import get_logger
from app.db.session import get_session_factory
from app.modules.analytics.telemetry_archive import ARTIFACT, export_ledger
from app.modules.backups.backup import members, snapshot
from app.modules.backups.rustic.cli import RusticError
from app.modules.storage import capacity_estimates
from app.modules.storage.capacity import CapacityManager, CapacityReservationHandle
from app.modules.storage.storage_backend.contracts import StorageObjectInfo
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_inventory import inventory
from app.runtime.maintenance import retain_storage_objects

logger = get_logger(__name__)

_TREE_PREFIX = ".printstash-capture-"
_CANCEL_POLL_S = 1.0


@dataclass(frozen=True)
class Capture:
    path: Path
    manifest_sha256: str
    file_count: int
    size_bytes: int


@dataclass(frozen=True)
class _Source:
    member: members.OwnedMember
    info: StorageObjectInfo


class _Cancellation:
    def __init__(self, cancelled: Callable[[], bool]) -> None:
        self._cancelled = cancelled
        self._next_poll = float("-inf")

    def check(self) -> None:
        now = time.monotonic()
        if now < self._next_poll:
            return
        self._next_poll = now + _CANCEL_POLL_S
        if self._cancelled():
            raise RusticError("rustic_cancelled")


@contextmanager
def capture(
    backup_id: str,
    created_at: datetime,
    cancelled: Callable[[], bool],
    *,
    repository: Path | None = None,
) -> Generator[Capture]:
    """Yield one complete recovery point, removed when the context ends.

    The caller holds ``exclusive_backup_operation``. ``repository`` is the local
    repository the tree will be written to, whose growth is reserved with it.
    Refusals raise ``RusticError``. A lack of space or a storage cleanup in
    progress raises the ``OperationError`` of its owner.
    """
    snapshot.require_database_backup_support()
    cancellation = _Cancellation(cancelled)
    cancellation.check()
    discard_dead_captures()
    with get_session_factory().scoped_session() as session:
        estimate = inventory(session).unique_owned_bytes
    estimate += snapshot.database_snapshot_size()
    with (
        CapacityManager(get_session_factory()).hold(
            f"snapshot:{backup_id}",
            capacity_estimates.snapshot_capture(estimate, 0, repository=repository),
        ) as claim,
        _private_tree(backup_id) as tree,
    ):
        try:
            with retain_storage_objects():
                sealed = _materialize(tree, created_at, claim, repository, cancellation)
        except OSError as exc:
            logger.exception("snapshot %s could not be staged", backup_id)
            raise RusticError(
                "rustic_storage_full"
                if exc.errno in (errno.ENOSPC, errno.EDQUOT)
                else "rustic_capture_failed"
            ) from exc
        yield sealed


def discard_dead_captures() -> None:
    """Remove the copies of the library that a killed process left behind."""
    for tree in settings.backup_dir.glob(f"{_TREE_PREFIX}*"):
        try:
            descriptor = os.open(tree, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                shutil.rmtree(tree)
            finally:
                os.close(descriptor)
        except BlockingIOError:
            continue
        except OSError:
            logger.warning("could not remove an interrupted capture", exc_info=True)


@contextmanager
def _private_tree(backup_id: str) -> Generator[Path]:
    """A lock marks the tree as live. Without lock support none is ever reaped."""
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=f"{_TREE_PREFIX}{backup_id}-", dir=settings.backup_dir
    ) as raw:
        descriptor = os.open(raw, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with suppress(OSError):
                fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield Path(raw)
        finally:
            os.close(descriptor)


def _materialize(
    tree: Path,
    created_at: datetime,
    claim: CapacityReservationHandle,
    repository: Path | None,
    cancellation: _Cancellation,
) -> Capture:
    database = tree / "db.sqlite3"
    with snapshot.sqlite_snapshot_file() as database_snapshot:
        selected = members.owned_members(database_snapshot)
        database_snapshot.replace(database)
    cancellation.check()
    ledger = export_ledger(tree / ARTIFACT)
    sources = list(_present_sources(selected, cancellation))
    claim.renew(
        capacity_estimates.snapshot_capture(
            database.stat().st_size
            + (int(ledger["size"]) if ledger is not None else 0)
            + sum(source.info.size for source in sources),
            len(sources),
            repository=repository,
        )
    )
    entries: list[members.ManifestEntry] = []
    for source in sources:
        name = _member_name(source.member.key)
        digest = _copy(source, tree / name, cancellation)
        if digest is None:
            continue
        entries.append(
            members.manifest_entry(
                name, source.member.key, size=source.info.size, sha256=digest
            )
        )
    manifest = members.compose_manifest(
        created_at=created_at, database=database, entries=entries, ledger=ledger
    )
    (tree / "manifest.json").write_bytes(manifest.content)
    cancellation.check()
    return Capture(
        path=tree,
        manifest_sha256=hashlib.sha256(manifest.content).hexdigest(),
        file_count=len(entries),
        size_bytes=manifest.payload_bytes,
    )


def _present_sources(
    selected: list[members.OwnedMember], cancellation: _Cancellation
) -> Iterator[_Source]:
    backend = get_backend()
    for member in selected:
        cancellation.check()
        info = backend.object_info(member.key)
        if info is None:
            if member.rebuildable:
                continue
            raise RusticError("rustic_source_missing")
        if member.expected_size is not None and info.size != member.expected_size:
            raise RusticError("rustic_source_changed")
        yield _Source(member, info)


def _member_name(key: str) -> str:
    """Name a file by its storage identity, so a later capture reuses the name.

    Two levels keep a directory small in a library of any size.
    """
    backend = get_backend()
    identity = hashlib.sha256(
        "\0".join(
            (backend.backend_name, backend.namespace_for(key), key),
        ).encode()
    ).hexdigest()
    return f"files/{identity[:2]}/{identity}"


def _copy(
    source: _Source, destination: Path, cancellation: _Cancellation
) -> str | None:
    """Copy and hash one file, or return ``None`` for a derivative that has gone.

    One read serves both, because a remote Vault pays for each.
    """
    backend = get_backend()
    member, info = source.member, source.info
    destination.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    written = 0
    try:
        with destination.open("xb") as target:
            for chunk in backend.stream_chunks(member.key):
                cancellation.check()
                written += len(chunk)
                if written > info.size:
                    raise RusticError("rustic_source_changed")
                target.write(chunk)
                digest.update(chunk)
    except FileNotFoundError as exc:
        destination.unlink(missing_ok=True)
        if member.rebuildable:
            return None
        raise RusticError("rustic_source_missing") from exc
    sha256 = digest.hexdigest()
    if (
        written != info.size
        or backend.object_info(member.key) != info
        or (
            member.expected_sha256 is not None
            and sha256 != member.expected_sha256.lower()
        )
    ):
        raise RusticError("rustic_source_changed")
    return sha256
