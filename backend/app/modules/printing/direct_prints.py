"""Tie a print PrintStash did not send to the revision the Library holds of it.

A slicer can send a file straight to the printer and hand the same bytes to the
Library, in either order. The name alone does not say which bytes were printed: a
later slice can reuse it, and so can another Model. A printer that reports the size
of the file settles that, so a name with the same size is evidence of the revision.

Moonraker can rewrite a file as it arrives, to mark its objects. It only adds lines,
so the printer then holds a larger file than the Library. While such a print runs it
belongs to the newest smaller revision of the only Model with its name, as weaker
evidence that a revision with the exact size still replaces.
"""

from __future__ import annotations

from collections.abc import Callable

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
from app.db.models.printing import ACTIVE_PRINT_STATE_PREDICATE
from app.db.projections import content_changed
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.printing import production_attempts, sent_files
from app.modules.printing.expenses import jobs as settlement_jobs
from app.modules.printing.expenses import late_material
from app.modules.printing.revision_names import LibraryRevision, basename

_UNSENT = ("external", "printer_history")


def _named(session: Session, remote_name: str) -> list[LibraryRevision]:
    """The live G-code revisions with this name, oldest version first."""
    return [
        LibraryRevision(file_id, model_id, filename, size)
        for file_id, model_id, filename, size in session.exec(
            select(
                NotNullable(col(File.id)),
                col(File.model_id),
                File.original_filename,
                File.size_bytes,
            )
            .join(Model, col(Model.id) == File.model_id)
            .where(
                File.file_type == FileType.GCODE,
                File.original_filename == basename(remote_name),
                live(File),
                live(Model),
            )
            .order_by(col(File.version), col(File.id))
        )
    ]


def _newest_of_one_model(revisions: list[LibraryRevision]) -> LibraryRevision | None:
    return revisions[-1] if len({row.model_id for row in revisions}) == 1 else None


def _exact(named: list[LibraryRevision], size: int) -> LibraryRevision | None:
    """The newest revision with this size, if only one Model has it."""
    return _newest_of_one_model([row for row in named if row.size_bytes == size])


def _rewritten(named: list[LibraryRevision], size: int) -> LibraryRevision | None:
    """The newest revision the printer can have added lines to, if one Model has all."""
    if _newest_of_one_model(named) is None:
        return None
    return _newest_of_one_model([row for row in named if 0 < row.size_bytes < size])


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
    if unknown is None:
        return True
    named = _named(session, job.remote_filename)
    if (revision := _exact(named, size)) is not None:
        _attach(job, revision)
    elif (revision := _rewritten(named, size)) is not None:
        _attach_by_name(job, revision)
    return True


def _attach(job: PrintJob, revision: LibraryRevision) -> None:
    job.file_id = revision.file_id
    job.model_id = revision.model_id
    job.artifact_evidence = (
        "vault" if job.source == "printer_history" else sent_files.evidence(revision)
    )


def _attach_by_name(job: PrintJob, revision: LibraryRevision) -> None:
    job.file_id = revision.file_id
    job.model_id = revision.model_id


def adopt(session: Session, file: File) -> int:
    """Give a revision the prints of it that were recorded before it arrived.

    A print the Library knew nothing about comes here, and so does one linked by its
    name to a file of another size. Nothing moves while another Model holds the same
    file. The caller commits.
    """
    if file.file_type is not FileType.GCODE or not file.size_bytes:
        return 0
    named = _named(session, file.original_filename)
    exact = _exact(named, file.size_bytes)
    moved = 0
    if exact is not None:
        for job_id in _recorded_with_size(session, file):
            moved += _move(session, job_id, exact, _attach)
    for job_id, size in _running_by_name(session, file):
        revision = _rewritten(named, size)
        if revision is not None and _exact(named, size) is None:
            moved += _move(session, job_id, revision, _attach_by_name)
    return moved


def _recorded_with_size(session: Session, file: File) -> list[int]:
    """Prints of this name and size that are on no revision, or on another size."""
    return [
        job_id
        for job_id, remote_name in session.exec(
            select(NotNullable(col(PrintJob.id)), PrintJob.remote_filename)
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
        if _same_name(remote_name, file)
    ]


def _running_by_name(session: Session, file: File) -> list[tuple[int, int]]:
    """Unfinished prints of this name without proof of their revision, with sizes.

    The database narrows by state alone: with another filter SQLite can prefer its
    index and read every print in history that never had a file.
    """
    return [
        (stored_id(job), job.printer_file_size)
        for job in session.exec(
            select(PrintJob)
            .where(ACTIVE_PRINT_STATE_PREDICATE, live(PrintJob))
            .order_by(col(PrintJob.id))
        )
        if job.source == "external"
        and job.artifact_evidence == "metadata_only"
        and job.printer_file_size is not None
        and job.printer_file_size > file.size_bytes
        and _same_name(job.remote_filename, file)
    ]


def _same_name(remote_name: str, file: File) -> bool:
    return basename(remote_name).lower() == file.original_filename.lower()


def _move(
    session: Session,
    job_id: int,
    revision: LibraryRevision,
    attach: Callable[[PrintJob, LibraryRevision], None],
) -> bool:
    job = production_attempts.lock_job(session, job_id)
    if job is None or job.file_id == revision.file_id:
        return False
    left = session.get_one(Model, job.model_id)
    attach(job, revision)
    job.updated_at = utcnow()
    session.add(job)
    attempt = production_attempts.record(session, job)
    if attempt is not None and job.source == "external":
        late_material.capture(session, attempt)
        settlement_jobs.request(session, attempt)
    if left.hash != SENTINEL_MODEL_HASH:
        content_changed(session, "model", [stored_id(left)])
    return True
