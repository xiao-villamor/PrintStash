"""Tie a print PrintStash did not send to the revision the Library holds of it.

A slicer can send a file straight to the printer and hand the same bytes to the
Library, in either order. The name alone does not say which bytes were printed: a
later slice can reuse it, and so can another Model. A printer that reports the size
of the file settles that, so a name with the same size is evidence of the revision.

Moonraker can rewrite a file as it arrives, to mark its objects. It only adds lines,
so the printer then holds a larger file than the Library. The print time and filament
that the slicer wrote in the file survive, so a smaller revision of the only Model with
that name is the one printed if they agree. A revision with the exact size replaces it.
"""

from __future__ import annotations

from collections.abc import Callable

from printstash_core.printers.history import SliceFacts
from sqlalchemy import NotNullable
from sqlalchemy import select as sa_select
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    SENTINEL_FILE_HASH,
    SENTINEL_MODEL_HASH,
    File,
    FileType,
    Metadata,
    Model,
    PrintJob,
)
from app.db.projections import content_changed
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.printing import production_attempts, sent_files
from app.modules.printing.expenses import jobs as settlement_jobs
from app.modules.printing.expenses import late_material
from app.modules.printing.revision_names import (
    LibraryRevision,
    basename,
    closest_slice,
)

_UNSENT = ("external", "printer_history")


def _named(session: Session, remote_name: str) -> list[LibraryRevision]:
    """The live G-code revisions with this name, oldest version first."""
    return [
        LibraryRevision(
            file_id, model_id, filename, size, SliceFacts(seconds, filament_mm)
        )
        for file_id, model_id, filename, size, seconds, filament_mm in session.execute(
            sa_select(
                NotNullable(col(File.id)),
                col(File.model_id),
                col(File.original_filename),
                col(File.size_bytes),
                col(Metadata.estimated_time_s),
                col(Metadata.filament_length_mm),
            )
            .join(Model, col(Model.id) == File.model_id)
            .outerjoin(Metadata, col(Metadata.file_id) == col(File.id))
            .where(
                col(File.file_type) == FileType.GCODE,
                col(File.original_filename) == basename(remote_name),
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


def _rewritten(
    named: list[LibraryRevision], size: int, sliced: SliceFacts
) -> LibraryRevision | None:
    """The revision the printer added lines to, if one Model has all with its name."""
    if _newest_of_one_model(named) is None:
        return None
    smaller = [row for row in named if 0 < row.size_bytes < size]
    closest = closest_slice(smaller, sliced)
    if closest is None or not sliced.agreement(closest.sliced):
        return None
    return closest


def keep_slice(job: PrintJob, sliced: SliceFacts) -> bool:
    """Keep what the printer read in the file. Whether that is news."""
    changed = False
    if sliced.seconds not in (None, job.printer_file_seconds):
        job.printer_file_seconds = sliced.seconds
        changed = True
    if sliced.filament_mm not in (None, job.printer_file_filament_mm):
        job.printer_file_filament_mm = sliced.filament_mm
        changed = True
    return changed


def observe(
    session: Session, job: PrintJob, size: int | None, sliced: SliceFacts
) -> bool:
    """Keep what the printer says of a running print's file and look for its revision.

    The size and the slicer's facts can arrive in different reports.
    """
    if job.source != "external" or job.finished_at is not None:
        return False
    changed = keep_slice(job, sliced)
    if size and job.printer_file_size != size:
        job.printer_file_size = size
        changed = True
    if not changed or not job.printer_file_size:
        return changed
    unknown = session.exec(
        select(col(Model.id)).where(
            Model.id == job.model_id, Model.hash == SENTINEL_MODEL_HASH
        )
    ).first()
    if unknown is None:
        return True
    named = _named(session, job.remote_filename)
    if (revision := _exact(named, job.printer_file_size)) is not None:
        _attach(job, revision)
    elif revision := _rewritten(named, job.printer_file_size, _printed_slice(job)):
        _attach_by_name(job, revision)
    return True


def _printed_slice(job: PrintJob) -> SliceFacts:
    return SliceFacts(job.printer_file_seconds, job.printer_file_filament_mm)


def _attach(job: PrintJob, revision: LibraryRevision) -> None:
    job.file_id = revision.file_id
    job.model_id = revision.model_id
    job.artifact_evidence = (
        "vault" if job.source == "printer_history" else sent_files.evidence(revision)
    )


def _attach_by_name(job: PrintJob, revision: LibraryRevision) -> None:
    job.file_id = revision.file_id
    job.model_id = revision.model_id
    if job.source == "printer_history":
        job.artifact_evidence = "vault"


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
    arrived = next((row for row in named if row.file_id == file.id), None)
    if arrived is None or arrived.sliced.seconds is None:
        return moved
    for job in _recorded_with_time(session, file, arrived.sliced.seconds):
        assert job.printer_file_size is not None
        revision = _rewritten(named, job.printer_file_size, _printed_slice(job))
        if revision is not None:
            moved += _move(session, stored_id(job), revision, _attach_by_name)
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


def _recorded_with_time(session: Session, file: File, seconds: int) -> list[PrintJob]:
    """Prints of a larger file with this name and print time, on no exact revision."""
    return [
        job
        for job in session.exec(
            select(PrintJob)
            .join(File, col(File.id) == PrintJob.file_id)
            .where(
                col(PrintJob.printer_file_seconds).in_(
                    (seconds - 1, seconds, seconds + 1)
                ),
                col(PrintJob.source).in_(_UNSENT),
                col(PrintJob.printer_file_size) > file.size_bytes,
                col(File.size_bytes) != col(PrintJob.printer_file_size),
                live(PrintJob),
            )
            .order_by(col(PrintJob.id))
        )
        if _same_name(job.remote_filename, file)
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
