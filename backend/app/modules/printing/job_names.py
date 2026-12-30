"""What people call a print job.

A printer gets an ASCII delivery name that its firmware can store, so a Chinese
or Cyrillic filename loses its own words there. A job is named after the Library
file behind it, and by the printer's name only when no file is known.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from itertools import batched
from pathlib import PurePosixPath
from typing import TypedDict

from sqlalchemy import NotNullable, select
from sqlmodel import Session, col

from app.db.models import CollectionRole, File, FileType, Model, PrintJob, User
from app.modules.identity import rbac
from app.modules.printing.printer_reports import bambu_identity, reported_text
from app.modules.printing.revision_names import (
    VaultMarker,
    delivered_stem,
    delivered_suffix,
)


@dataclass(frozen=True, slots=True)
class JobFile:
    """The file behind a job; both names are None when the reader may not see it."""

    file_type: FileType
    name: str | None
    model_name: str | None


class JobNames(TypedDict):
    """The names an API answer gives a job."""

    display_name: str
    model_name: str | None


def job_files(
    session: Session, reader: User | None, jobs: Iterable[PrintJob]
) -> dict[int, JobFile]:
    """The file of every job, read in bounded batches. No *reader* sees them all."""
    found: dict[int, JobFile] = {}
    for ids in batched({job.file_id for job in jobs}, 500, strict=False):
        rows = session.execute(
            select(
                NotNullable(col(File.id)),
                col(File.file_type),
                col(File.original_filename),
                col(Model.name),
                col(Model.collection_id),
            )
            .join(Model, col(Model.id) == col(File.model_id))
            .where(col(File.id).in_(ids))
        ).all()
        roles = (
            rbac.effective_roles_for_collections(
                session, reader, (collection_id for *_, collection_id in rows)
            )
            if reader is not None
            else {}
        )
        for file_id, file_type, name, model_name, collection_id in rows:
            readable = reader is None or rbac.role_allows(
                roles[collection_id], CollectionRole.VIEW
            )
            found[file_id] = (
                JobFile(file_type, name, model_name)
                if readable
                else JobFile(file_type, None, None)
            )
    return found


def reported_name(remote_name: str) -> str:
    """A printer's own name for a file, without the marker a delivery adds."""
    if VaultMarker.read(remote_name) is None:
        return remote_name
    return f"{delivered_stem(remote_name)}{delivered_suffix(remote_name)}"


def _bambu_print_name(told: PrintJob | Mapping[str, object]) -> str | None:
    """What a Bambu printer calls a print; its file can be just ``plate_1.gcode``."""

    def field(name: str) -> str | None:
        return reported_text(
            told.get(name) if isinstance(told, Mapping) else getattr(told, name)
        )

    if not bambu_identity(told) and field("external_gcode_file") is None:
        return None
    return field("external_display_name")


def running_name(filename: str, print_stats: Mapping[str, object]) -> str:
    """The name of a print the printer reports and no job explains."""
    return reported_name(_bambu_print_name(print_stats) or filename)


def display_name(job: PrintJob, file: JobFile | None) -> str:
    """The Library name of the file and plate *job* was sent as.

    A job without a delivery name of ours, such as one started at the printer,
    keeps the name the printer gave its print, or else its file.
    """
    remote = job.remote_filename
    marker = VaultMarker.read(remote)
    if marker is None and (print_name := _bambu_print_name(job)) is not None:
        remote, marker = print_name, VaultMarker.read(print_name)
    if (
        marker is None
        or marker.file_id != job.file_id
        or file is None
        or file.name is None
    ):
        return reported_name(remote)
    suffix = delivered_suffix(remote)
    if not suffix:
        return file.name
    plate = f"-plate-{job.plate_index}" if job.plate_index is not None else ""
    stem = PurePosixPath(file.name).stem
    if suffix.lower() == ".gcode.3mf" and stem.lower().endswith(".gcode"):
        stem = PurePosixPath(stem).stem
    return f"{stem}{plate}{suffix}"


def shown_names(job: PrintJob, file: JobFile | None) -> JobNames:
    """The names of *job*, without its Model when *file* is unknown or hidden."""
    return JobNames(
        display_name=display_name(job, file),
        model_name=file.model_name if file is not None else None,
    )


def delivers(job: PrintJob, reported: str) -> bool:
    """Whether *reported* is the file *job* sent, however the printer spells it."""
    if job.remote_filename == reported:
        return True
    marker = VaultMarker.read(reported)
    return (
        marker is not None
        and marker == VaultMarker.read(job.remote_filename)
        and delivered_stem(reported) == delivered_stem(job.remote_filename)
    )
