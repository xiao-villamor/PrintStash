"""The order of the waiting jobs that share a priority."""

from app.db.models import PrintJob, PrintJobState


def others(rows: list[PrintJob], job: PrintJob) -> list[PrintJob]:
    """The other waiting jobs of the priority of *job*, in their order."""
    return sorted(
        (
            row
            for row in rows
            if row.id != job.id
            and row.priority == job.priority
            and row.state == PrintJobState.QUEUED
            and row.deleted_at is None
        ),
        key=lambda row: (row.queue_position, row.created_at, row.id or 0),
    )


def turn_among(
    queued: list[PrintJob], job: PrintJob, position: int, seen_printers: set[int] | None
) -> int:
    """Where *job* goes for *position* to be its place among the jobs a person sees.

    ``None`` sees every job. The others keep their turn: the job moves only past the
    visible ones it was moved past.
    """
    seen = [
        index
        for index, row in enumerate(queued)
        if seen_printers is None or row.printer_id in seen_printers
    ]
    now = sum(
        (row.queue_position, row.created_at, row.id or 0)
        < (job.queue_position, job.created_at, job.id or 0)
        for row in queued
    )
    before = sum(index < now for index in seen)
    place = min(position - 1, len(seen))
    if place == before:
        return now
    return seen[place] if place < before else seen[place - 1] + 1
