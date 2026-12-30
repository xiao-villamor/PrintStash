"""The progress of a job, read from where the printer page reads it.

A job's own row follows its printer with a delay, and keeps the last value it
was given when a printer that sends only changes goes quiet. So a running job
takes the progress of the last committed report, as long as that report is
about this job.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlmodel import Session

from app.db.models import PrintJob, PrintJobState
from app.db.stored_ids import stored_id
from app.modules.printing.observations import active_prints
from app.modules.printing.run_matching import OBSERVED_ACTIVE_JOB_STATES


def shown_progress(session: Session, jobs: Sequence[PrintJob]) -> dict[int, float]:
    """What to show for every job, from one read of the printers that print."""
    live = {
        observed.job_id: observed.progress
        for observed in active_prints(
            session,
            {
                job.printer_id
                for job in jobs
                if job.printer_id is not None
                and job.state in OBSERVED_ACTIVE_JOB_STATES
            },
        ).values()
    }
    return {stored_id(job): _progress(job, live.get(job.id)) for job in jobs}


def _progress(job: PrintJob, reported: float | None) -> float:
    if job.state is PrintJobState.COMPLETED:
        return 1.0
    if job.state in OBSERVED_ACTIVE_JOB_STATES and reported is not None:
        return reported
    return job.progress
