"""The Jobs behind an export: write its files, and remove them once expired."""

from __future__ import annotations

import logging
import shutil
import time

from sqlmodel import Session, col, or_, select

from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import (
    ACTIVE_JOB_STATES,
    Job,
    JobKind,
    LaneName,
    MultipartExport,
)
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.storage.artifact_content import ArtifactContentError
from app.modules.work.contracts import JobContext, JobDefinition, JobOutcome, Step
from app.modules.work.sources import ScheduleSource, fixed
from app.runtime.native_admission import AdmissionTooLarge

from . import requests, writer

logger = logging.getLogger(__name__)

_TOO_LARGE = (ThumbnailFailureReason.RESOURCE_LIMIT, ThumbnailFailureReason.TIMEOUT)
_CLEANUP_BATCH = 200
_ORPHAN_AGE_SECONDS = 3600


def _export(ctx: JobContext) -> None:
    export_id = requests.export_id_of(ctx.subject_key)
    ctx.update(stage="inspecting")
    try:
        result = writer.write(
            export_id,
            progress=lambda done, total: ctx.update(
                stage="archiving", processed=done, total=total
            ),
        )
    except OperationError as exc:
        ctx.finish(JobOutcome.FAILED, error=exc.code, retryable=False)
        return
    except (AdmissionTooLarge, ArtifactContentError, MeshWorkerError) as exc:
        logger.warning("multipart export %s stopped", export_id, exc_info=True)
        too_large = isinstance(exc, AdmissionTooLarge) or (
            isinstance(exc, MeshWorkerError) and exc.reason in _TOO_LARGE
        )
        error = (
            "multipart_export_too_large_for_server"
            if too_large
            else "multipart_export_failed"
        )
        ctx.finish(JobOutcome.FAILED, error=error, retryable=False)
        return
    with get_session_factory().scoped_session() as session:
        begin_write(session, immediate=True)
        row = session.get(MultipartExport, export_id)
        if row is None:
            shutil.rmtree(requests.directory(export_id), ignore_errors=True)
            ctx.finish(
                JobOutcome.FAILED, error="multipart_export_not_found", retryable=False
            )
            return
        row.file_count = len(result.exported)
        row.expires_at = utcnow() + requests.KEPT_FOR
        session.add(row)
        session.commit()
    ctx.finish(
        JobOutcome.COMPLETED,
        completion="partial" if result.left_out else "complete",
        result=result.model_dump(mode="json"),
    )


def _withdraw(session: Session, subject_key: str) -> None:
    """A cancelled export keeps nothing; the next cleanup removes its files."""
    row = session.get(MultipartExport, requests.export_id_of(subject_key))
    if row is not None:
        row.expires_at = utcnow()
        session.add(row)


def _retry(session: Session, subject_key: str) -> bool:
    row = session.get(MultipartExport, requests.export_id_of(subject_key))
    if row is None:
        return False
    row.expires_at = utcnow() + requests.KEPT_FOR
    session.add(row)
    return True


def remove_expired() -> int:
    """Delete expired exports with their files, then directories nobody owns."""
    removed = 0
    with get_session_factory().scoped_session() as session:
        expired = session.exec(
            select(MultipartExport.id)
            .outerjoin(Job, col(Job.id) == col(MultipartExport.job_id))
            .where(
                MultipartExport.expires_at <= utcnow(),
                or_(col(Job.id).is_(None), col(Job.state).not_in(ACTIVE_JOB_STATES)),
            )
            .order_by(col(MultipartExport.expires_at).asc())
            .limit(_CLEANUP_BATCH)
        ).all()
    for export_id in expired:
        with get_session_factory().scoped_session() as session:
            begin_write(session, immediate=True)
            row = session.exec(
                select(MultipartExport)
                .where(
                    MultipartExport.id == export_id,
                    MultipartExport.expires_at <= utcnow(),
                )
                .with_for_update()
            ).first()
            if row is None:
                continue
            shutil.rmtree(requests.directory(export_id), ignore_errors=True)
            session.delete(row)
            session.commit()
            removed += 1
    return removed + _remove_orphans()


def _remove_orphans() -> int:
    """A purged set or a restored database leaves directories without a row."""
    root = requests.root()
    if not root.is_dir():
        return 0
    before = time.time() - _ORPHAN_AGE_SECONDS
    old = [entry for entry in root.iterdir() if entry.stat().st_mtime < before]
    with get_session_factory().scoped_session() as session:
        orphans = [
            entry for entry in old if session.get(MultipartExport, entry.name) is None
        ]
    for entry in orphans:
        shutil.rmtree(entry, ignore_errors=True)
    return len(orphans)


def _cleanup(ctx: JobContext) -> None:
    ctx.update(result={"exports_removed": remove_expired()})


def definitions() -> list[JobDefinition]:
    return [
        JobDefinition(
            name=JobKind.LIBRARY_MULTIPART_EXPORT,
            lane=LaneName.DERIVE_NATIVE,
            steps=(Step("library.multipart_export.write", _export),),
            cancel=_withdraw,
            retry=_retry,
            label="Multipart 3MF exports",
            survives_restore=False,
        ),
        JobDefinition(
            name=JobKind.LIBRARY_EXPORT_CLEANUP,
            lane=LaneName.PERIODIC,
            steps=(Step("library.export_cleanup.remove", _cleanup),),
            source=ScheduleSource(JobKind.LIBRARY_EXPORT_CLEANUP, fixed("17 * * * *")),
            label="Expired export cleanup",
        ),
    ]
