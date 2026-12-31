"""Tie a print PrintStash did not send to the revision the Library holds of it.

A slicer can send a file straight to the printer and hand the same bytes to the
Library, in either order. The name alone does not say which bytes were printed: a
later slice can reuse it, and so can another Model. A printer that reports the size
of the file settles that, so a name with the same size is evidence of the revision.
"""

from __future__ import annotations

from sqlalchemy import NotNullable
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    SENTINEL_FILE_HASH,
    SENTINEL_MODEL_HASH,
    File,
    FileType,
    Model,
    PrintJob,
)
from app.db.projections import content_changed
from app.db.scopes import live
from app.modules.printing import production_attempts, sent_files
from app.modules.printing.expenses import jobs as settlement_jobs
from app.modules.printing.expenses import late_material
from app.modules.printing.revision_names import LibraryRevision, basename

_UNSENT = ("external", "printer_history")


def _printed(session: Session, remote_name: str, size: int) -> LibraryRevision | None:
    """The newest live revision with this name and size, if only one Model has it."""
    name = basename(remote_name)
    found = [
        LibraryRevision(file_id, model_id, filename, size)
        for file_id, model_id, filename in session.exec(
            select(
                NotNullable(col(File.id)), col(File.model_id), File.original_filename
            )
            .join(Model, col(Model.id) == File.model_id)
            .where(
                File.size_bytes == size,
                File.file_type == FileType.GCODE,
                File.original_filename == name,
                live(File),
                live(Model),
            )
            .order_by(col(File.version), col(File.id))
        )
    ]
    return found[-1] if len({row.model_id for row in found}) == 1 else None


def observe(session: Session, job: PrintJob, size: int | None) -> bool:
    """Keep the size of the file a running print uses and look for its revision."""
    if (
        not size
        or job.source != "external"
        or job.finished_at is not None
        or job.printer_file_size == size
    ):
        return False
    job.printer_file_size = size
    unknown = session.exec(
        select(col(Model.id)).where(
            Model.id == job.model_id, Model.hash == SENTINEL_MODEL_HASH
        )
    ).first()
    revision = _printed(session, job.remote_filename, size) if unknown else None
    if revision is not None:
        _attach(job, revision)
    return True


def _attach(job: PrintJob, revision: LibraryRevision) -> None:
    job.file_id = revision.file_id
    job.model_id = revision.model_id
    job.artifact_evidence = (
        "vault" if job.source == "printer_history" else sent_files.evidence(revision)
    )


def adopt(session: Session, file: File) -> int:
    """Give a revision the prints of it that were recorded before it arrived.

    A print the Library knew nothing about comes here, and so does one linked by its
    name to a file of another size. Nothing moves while another Model holds the same
    file. The caller commits.
    """
    if file.file_type is not FileType.GCODE or not file.size_bytes:
        return 0
    revision = _printed(session, file.original_filename, file.size_bytes)
    if revision is None:
        return 0
    name = file.original_filename.lower()
    waiting = [
        (job_id, digest != SENTINEL_FILE_HASH)
        for job_id, remote_name, digest in session.exec(
            select(NotNullable(col(PrintJob.id)), PrintJob.remote_filename, File.sha256)
            .join(File, col(File.id) == PrintJob.file_id)
            .where(
                PrintJob.printer_file_size == file.size_bytes,
                col(PrintJob.source).in_(_UNSENT),
                (File.sha256 == SENTINEL_FILE_HASH)
                | (File.size_bytes != file.size_bytes),
                live(PrintJob),
            )
            .order_by(col(PrintJob.id))
        )
        if basename(remote_name).lower() == name
    ]
    left: set[int] = set()
    for job_id, linked in waiting:
        job = production_attempts.lock_job(session, job_id)
        if job is None:
            continue
        if linked:
            left.add(job.model_id)
        _attach(job, revision)
        job.updated_at = utcnow()
        session.add(job)
        attempt = production_attempts.record(session, job)
        if attempt is not None and job.source == "external":
            late_material.capture(session, attempt)
            settlement_jobs.request(session, attempt)
    if left:
        content_changed(session, "model", sorted(left))
    return len(waiting)
