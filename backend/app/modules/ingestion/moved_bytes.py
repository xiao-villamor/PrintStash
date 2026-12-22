"""Staged bytes that a killed import had already moved into storage."""

from __future__ import annotations

from pathlib import Path

from sqlmodel import select

from app.db.models import OwnedStorageObject, StagingLease, StorageObjectState
from app.db.session import SessionFactory
from app.db.transactions import begin_write
from app.modules.storage.hashing import sha256_file
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import provider_ref_for_backend


def restore_moved_bytes(session_factory: SessionFactory, job_id: str) -> None:
    """Bring back the staged file a dead execution had already moved into storage.

    Publication consumes the staged file before the File row commits. A process
    killed in between leaves the only copy in an object nothing adopted. Copy it
    back when it is still what was received, and leave the object to the orphan
    sweep, which owns it.
    """
    with session_factory.scoped_session() as session:
        lease = session.exec(
            select(StagingLease).where(StagingLease.job_id == job_id)
        ).first()
        if lease is None or lease.sha256 is None or Path(lease.path).exists():
            return
        lease_id, staged, digest = lease.id, Path(lease.path), lease.sha256
        backend = get_backend()
        moved = [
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
    incoming = staged.with_name(f"{staged.name}.restoring")
    for key in moved:
        if not backend.exists(key):
            continue
        staged.parent.mkdir(parents=True, exist_ok=True)
        incoming.unlink(missing_ok=True)
        try:
            backend.download_to_path(key, incoming)
            if sha256_file(incoming) != digest:
                continue
            incoming.rename(staged)
        finally:
            incoming.unlink(missing_ok=True)
        restored = staged.lstat()
        with session_factory.scoped_session() as session:
            begin_write(session, immediate=True)
            lease = session.get(StagingLease, lease_id)
            if lease is not None:
                lease.device = restored.st_dev
                lease.inode = restored.st_ino
                lease.ctime_ns = restored.st_ctime_ns
                session.add(lease)
                session.commit()
        return
