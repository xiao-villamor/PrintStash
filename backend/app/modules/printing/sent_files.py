"""Files that wait at a printer, and the print a person starts from one.

PrintStash sends a file under a name that carries its revision and digest. The
print stays one started at the printer: only its file is no longer unknown, so
the copy on the card is not fetched into the Library a second time.
"""

from __future__ import annotations

from collections.abc import Mapping

from printstash_core.printers.bambu_run_start import extracted_plate
from sqlalchemy import ColumnElement
from sqlmodel import Session, col, select

from app.db.models import Model, PrintJob, PrintJobState
from app.db.scopes import live
from app.modules.media.sliced_gcode import is_sliced_filename
from app.modules.printing.printer_reports import reported_text
from app.modules.printing.revision_names import LibraryRevision, marked_revisions


def only_sent(job: PrintJob) -> bool:
    """Whether a completed job is a transfer that never asked for a print."""
    return (
        job.source == "vault"
        and job.state is PrintJobState.COMPLETED
        and job.started_at is None
        and job.start_requested_at is None
    )


def asked_for_a_print() -> ColumnElement[bool]:
    """The jobs ``only_sent`` leaves, for a query that counts prints."""
    return (
        (col(PrintJob.source) != "vault")
        | (col(PrintJob.state) != PrintJobState.COMPLETED)
        | col(PrintJob.started_at).is_not(None)
        | col(PrintJob.start_requested_at).is_not(None)
    )


def _printed_file(print_stats: Mapping[str, object]) -> str | None:
    """The one name that says which file the printer took.

    Some families print the G-code they took out of a project. Then the address
    of the project decides, and the name of the print only without an address.
    """
    file = reported_text(print_stats.get("external_gcode_file"))
    if extracted_plate(file) is None:
        return file or reported_text(print_stats.get("filename"))
    return reported_text(print_stats.get("external_artifact_path")) or reported_text(
        print_stats.get("external_display_name")
    )


def printed(
    session: Session, print_stats: Mapping[str, object]
) -> LibraryRevision | None:
    """The live revision a run that begins is printing, or None when unproven.

    Ask with the first report of the run: only that one carries the address.
    """
    name = _printed_file(print_stats)
    revision = marked_revisions(session, [name]).get(name) if name else None
    if revision is None:
        return None
    kept = select(col(Model.id)).where(col(Model.id) == revision.model_id, live(Model))
    return revision if session.exec(kept).first() is not None else None


def evidence(revision: LibraryRevision) -> str:
    """How a job records that the Library already holds the file it prints."""
    return (
        "project_archived"
        if is_sliced_filename(revision.filename)
        else "gcode_archived"
    )
