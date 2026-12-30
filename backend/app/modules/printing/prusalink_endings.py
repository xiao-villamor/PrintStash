"""Decide whose end a nameless PrusaLink result is.

PrusaLink drops the job the moment a print is over. What is left is a state
that names neither the print nor its ID, and it stays until somebody dismisses
it at the printer. While PrintStash listens, the print it watched is the one
that ended. After a gap, another print may have come and gone in between.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlmodel import Session, col, select

from app.core.time import ensure_utc
from app.db.models import PrintJob, PrintJobState
from app.db.scopes import live
from app.modules.printing.run_matching import OBSERVED_ACTIVE_JOB_STATES

ENDED_STATES = frozenset({"complete", "cancelled", "error"})
TOO_SHORT_FOR_ANOTHER_PRINT = timedelta(minutes=5)
"""Stop a print, clear the bed, heat up and print something else: not in this."""


@dataclass(frozen=True)
class FirstReport:
    """The first report after PrintStash lost sight of a print, and what it knew."""

    received_at: datetime
    last_seen_running: datetime | None
    """When this process last saw the printer print, if it did."""


def has_error_without_job(snapshot: dict[str, dict[str, object]]) -> bool:
    """Whether the printer is in ERROR and has dropped its print.

    ATTENTION is another matter: the printer waits for a person and can go on.
    """
    print_stats = snapshot.get("print_stats", {})
    return (
        print_stats.get("state") == "attention"
        and snapshot.get("prusalink", {}).get("attention") is False
        and not print_stats.get("filename")
        and not print_stats.get("run_id")
    )


def job_ended_in_gap(
    session: Session, printer_id: int, first: FirstReport
) -> PrintJob | None:
    """The open job this end belongs to, or None when it could be another print's.

    One that was started and not seen printing yet can be the one that ended. A gap
    of less than no time means that the clock was set back.
    """
    open_jobs = session.exec(
        select(PrintJob)
        .where(
            PrintJob.printer_id == printer_id,
            col(PrintJob.state).in_(
                (PrintJobState.STARTED, *OBSERVED_ACTIVE_JOB_STATES)
            ),
            col(PrintJob.finished_at).is_(None),
            live(PrintJob),
        )
        .limit(2)
    ).all()
    if len(open_jobs) != 1:
        return None
    [job] = open_jobs
    if job.state not in OBSERVED_ACTIVE_JOB_STATES:
        return None
    last_heard = max(
        ensure_utc(seen)
        for seen in (job.updated_at, first.last_seen_running)
        if seen is not None
    )
    gap = ensure_utc(first.received_at) - last_heard
    return job if abs(gap) < TOO_SHORT_FOR_ANOTHER_PRINT else None
