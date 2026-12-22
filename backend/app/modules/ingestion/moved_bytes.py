"""Staged bytes that a killed import had already moved into storage."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from sqlmodel import Session, select

from app.db.models import OwnedStorageObject, StagingLease, StorageObjectState
from app.db.session import SessionFactory
from app.db.transactions import begin_write
from app.modules.storage.hashing import sha256_file, sha256_stream
from app.modules.storage.storage_backend.contracts import StorageBackend
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import provider_ref_for_backend

from .staging_leases import still_received


def restore_moved_bytes(session_factory: SessionFactory, job_id: str) -> None:
    """Bring back the staged file a dead execution had already moved into storage.

    Publication consumes the staged file before the File row commits. A process
    killed in between leaves the only copy in an object nothing adopted. Copy it
    back when it is still what was received, and leave the object to the orphan
    sweep, which owns it.

    A process killed during this recovery can leave the copy in place under an
    identity the lease does not know. It is taken for the received file only when
    its content is. Any other file at that path is left alone.

    Imports of the same bytes share the candidates, so one that cannot be read
    does not decide for the rest. The failure is raised only when none could be
    brought back: the bytes are still in storage, and a later attempt can read them.
    """
    with session_factory.scoped_session() as session:
        lease = session.exec(
            select(StagingLease).where(StagingLease.job_id == job_id)
        ).first()
        if lease is None or lease.sha256 is None or still_received(lease):
            return
        lease_id, staged = lease.id, Path(lease.path)
        digest, size_bytes = lease.sha256, lease.size_bytes
        identified = lease.inode is not None
        backend = get_backend()
        moved = _moved_keys(session, backend, digest)
    if os.path.lexists(staged):
        if identified:
            received = _identity_of_received(
                staged, digest=digest, size_bytes=size_bytes
            )
            if received is not None:
                _record_identity(session_factory, lease_id, received)
        return
    failure: Exception | None = None
    for key in moved:
        try:
            restored = _copied_back(backend, key, staged, digest=digest)
        except FileNotFoundError:
            continue
        except Exception as exc:
            failure = failure or exc
            continue
        if restored is not None:
            _record_identity(session_factory, lease_id, restored)
            return
    if failure is not None:
        raise failure


def may_be_restored(session: Session, lease: StagingLease) -> bool:
    """Whether another attempt could still recover the bytes this lease lost.

    Reads no content, because a retry asks this while it holds the writer. The
    attempt itself proves the bytes are the received ones.
    """
    if lease.sha256 is None:
        return False
    try:
        current = Path(lease.path).lstat()
    except FileNotFoundError:
        return bool(_moved_keys(session, get_backend(), lease.sha256))
    except OSError:
        return False
    return (
        lease.inode is not None
        and stat.S_ISREG(current.st_mode)
        and current.st_size == lease.size_bytes
    )


def _moved_keys(session: Session, backend: StorageBackend, digest: str) -> list[str]:
    """The objects with these bytes that no committed Artifact has adopted."""
    return [
        row.key
        for row in session.exec(
            select(OwnedStorageObject).where(
                OwnedStorageObject.state == StorageObjectState.PENDING,
                OwnedStorageObject.object_kind == "artifact",
                OwnedStorageObject.sha256 == digest,
                OwnedStorageObject.backend == backend.backend_name,
            )
        )
        if row.provider_ref
        == provider_ref_for_backend(backend, namespace=row.namespace)
    ]


def _copied_back(
    backend: StorageBackend, key: str, staged: Path, *, digest: str
) -> os.stat_result | None:
    """Copy one object to the staged path, unless its bytes are not the received ones."""
    if not backend.exists(key):
        return None
    incoming = staged.with_name(f"{staged.name}.restoring")
    staged.parent.mkdir(parents=True, exist_ok=True)
    incoming.unlink(missing_ok=True)
    try:
        backend.download_to_path(key, incoming)
        if sha256_file(incoming) != digest:
            return None
        incoming.rename(staged)
    finally:
        incoming.unlink(missing_ok=True)
    return staged.lstat()


def _identity_of_received(
    staged: Path, *, digest: str, size_bytes: int
) -> os.stat_result | None:
    """The identity of the file at the staged path, if its content was received."""
    if not stat.S_ISREG(staged.lstat().st_mode):
        return None
    descriptor = os.open(staged, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size != size_bytes:
            return None
        if sha256_stream(stream) != digest:
            return None
        after = os.fstat(stream.fileno())
    unchanged = (before.st_size, before.st_mtime_ns, before.st_ctime_ns) == (
        after.st_size,
        after.st_mtime_ns,
        after.st_ctime_ns,
    )
    return after if unchanged else None


def _record_identity(
    session_factory: SessionFactory, lease_id: str, identity: os.stat_result
) -> None:
    with session_factory.scoped_session() as session:
        begin_write(session, immediate=True)
        lease = session.get(StagingLease, lease_id)
        if lease is not None:
            lease.device = identity.st_dev
            lease.inode = identity.st_ino
            lease.ctime_ns = identity.st_ctime_ns
            session.add(lease)
            session.commit()
