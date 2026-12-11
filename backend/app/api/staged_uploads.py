"""Shared request intake for staged Artifact uploads."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

from fastapi import HTTPException, UploadFile, status
from sqlmodel import Session

from app.core.config import settings
from app.db.models import IngestRequestKind, User
from app.modules.ingestion import requests, staging_leases
from app.modules.storage import storage
from app.modules.work import service as work_service
from app.schemas.jobs import JobAccepted


def stage_upload(upload: UploadFile, suffix: str) -> tuple[Path, int, str]:
    """Stream an UploadFile into the staging dir; reject if it exceeds the limit."""
    staged = settings.incoming_dir / f"{uuid.uuid4().hex}{suffix}"
    digest = hashlib.sha256()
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
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="upload_too_large",
        ) from exc
    return staged, size, digest.hexdigest()


def accept_staged(
    session: Session,
    *,
    kind: IngestRequestKind,
    user: User,
    staged: Path,
    size: int,
    sha256: str,
    **columns,
) -> JobAccepted:
    """Record the request, its Job and its lease together; then dispatch.

    Capacity is checked by the lease before anything is recorded. A request
    that cannot be recorded leaves no staged bytes behind.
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
        # Read before the commit expires the row: afterwards it is a second
        # transaction.
        job_id = request.job_id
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
