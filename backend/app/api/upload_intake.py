"""Stage uploaded bytes and record the ingest Job that owns them."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from fastapi import HTTPException, status
from sqlmodel import Session
from starlette.datastructures import UploadFile

from app.core.config import settings
from app.db.models import IngestRequestKind, User
from app.modules.ingestion import requests, staging_leases
from app.modules.storage import storage
from app.modules.work import service as work_service
from app.schemas.jobs import JobAccepted


class ByteObserver(Protocol):
    def update(self, data: bytes, /) -> object: ...


class _ObservedDigest:
    def __init__(self, observer: ByteObserver | None) -> None:
        self._sha256 = hashlib.sha256()
        self._observer = observer

    def update(self, data: bytes, /) -> None:
        self._sha256.update(data)
        if self._observer is not None:
            self._observer.update(data)

    def hexdigest(self) -> str:
        return self._sha256.hexdigest()


def stage_upload(
    upload: UploadFile, suffix: str, *, observer: ByteObserver | None = None
) -> tuple[Path, int, str]:
    """Stream an UploadFile into the staging dir; reject if empty or too large.

    ``observer`` sees each chunk once, in order, as it is written.
    """
    staged = settings.incoming_dir / f"{uuid.uuid4().hex}{suffix}"
    digest = _ObservedDigest(observer)
    from app.db.session import get_session_factory
    from app.modules.storage.capacity import CapacityManager, CapacityResource

    declared_size = getattr(upload, "size", None)
    estimate = declared_size if declared_size is not None else settings.max_upload_bytes
    try:
        with CapacityManager(get_session_factory()).hold(
            f"upload:{staged.name}",
            [CapacityResource.for_path(staged.parent, estimate, role="upload staging")],
            transient=True,
        ):
            size = storage.stream_to_path(
                upload.file,
                staged,
                max_bytes=settings.max_upload_bytes,
                digest=digest,
            )
    except storage.UploadTooLarge as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="upload_too_large",
        ) from exc
    if size == 0:
        staged.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="empty_file"
        )
    return staged, size, digest.hexdigest()


def accept_staged(
    session: Session,
    *,
    kind: IngestRequestKind,
    user: User,
    staged: Path,
    size: int,
    sha256: str,
    record_with: Callable[[Session, str], None] | None = None,
    **columns,
) -> JobAccepted:
    """Record the request, its Job and its lease together; then dispatch.

    Capacity is checked by the lease before anything is recorded. A request
    that cannot be recorded leaves no staged bytes behind. ``record_with``
    writes what must exist exactly when the Job does.
    """
    assert user.id is not None
    try:
        request = requests.create(session, kind=kind, owner_user_id=user.id, **columns)
        staging_leases.create_job_lease(
            session,
            job_id=request.job_id,
            owner_user_id=user.id,
            path=staged,
            size_bytes=size,
            sha256=sha256,
        )
        job_id = request.job_id
        if record_with is not None:
            record_with(session, job_id)
        session.commit()
    except staging_leases.StagingCapacityExceeded as exc:
        session.rollback()
        staged.unlink(missing_ok=True)
        raise HTTPException(
            status_code=507, detail="staging_capacity_exceeded"
        ) from exc
    except Exception:
        session.rollback()
        staged.unlink(missing_ok=True)
        raise
    work_service.dispatch(job_id, requests.DEFINITIONS[kind])
    return JobAccepted(job_id=job_id)
