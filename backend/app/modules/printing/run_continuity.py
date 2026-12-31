"""Tell the print a Bambu printer goes on with from another print of its file.

A print can lose or gain its IDs while it runs. A power cut makes the printer
forget them, and a print chosen on its screen can get them some reports late.
The name is no proof: some printers print a file left on the card again, from
the start, when they get power back. So a recorded print is only continued when
the reports show it could not be a new one. ADR 0032 holds the reasons.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import Enum

from app.core.time import ensure_utc
from app.db.models import OperatorGateState, PrintJob, PrintJobState
from app.db.models.types import PROVIDER_JOB_DISAPPEARED
from app.modules.printing.printer_reports import bambu_identity
from app.modules.printing.run_matching import (
    OBSERVED_ACTIVE_JOB_STATES,
    RunReport,
    bambu_identity_matches,
)

_EARLY_LAYERS = 2
"""A new print shows layer 1, or 2 when a report is late."""

_PROGRESS_STEP = 0.01
_QUIETEST_PROFILE = 2
"""The quiet speed profile takes twice the time of the normal one."""


class Resumption(Enum):
    """What a run that began after a print vanished is."""

    SAME_PRINT = "same_print"
    ANOTHER_PRINT = "another_print"
    NOT_SHOWN_YET = "not_shown_yet"
    """It has not printed a layer, so either is possible."""


def _ids(job: PrintJob) -> set[str]:
    ids = set(bambu_identity(job).values())
    return ids or ({job.provider_job_id} if job.provider_job_id else set())


def _has_its_ids(job: PrintJob, report: RunReport) -> bool:
    """Prints of one project share its ID, so any other ID that differs decides."""
    recorded = bambu_identity(job)
    if recorded:
        return bambu_identity_matches(report.identity, recorded)
    return job.provider_job_id in report.identity.values()


def _names_its_file(job: PrintJob, report: RunReport) -> bool:
    """X1, P2 and H2 name the plate inside the project, so the title must agree."""
    return job.remote_filename == report.filename and (
        report.filename.lower().endswith(".3mf")
        or job.external_display_name == report.display_name
    )


def resumes(job: PrintJob, report: RunReport) -> Resumption:
    """Whether an active run takes up ``job``, which vanished from its printer.

    The first layer it prints decides, and it must be seen: a run already under
    way when this connection began could have started from nothing. Only the
    same IDs vouch for that one. A bed declared clear rules the print out.
    """
    reached = job.external_current_layer or 0
    same_ids = _has_its_ids(job, report)
    if (
        job.state is not PrintJobState.FAILED
        or job.error != PROVIDER_JOB_DISAPPEARED
        or job.operator_gate_state is OperatorGateState.RELEASED
        or reached <= _EARLY_LAYERS
        or not (same_ids or (not report.identity and _names_its_file(job, report)))
    ):
        return Resumption.ANOTHER_PRINT
    if report.first_layer is None:
        went_on = same_ids and (report.layer or 0) >= reached
    elif report.first_layer == 0:
        return Resumption.NOT_SHOWN_YET
    else:
        went_on = report.first_layer >= max(reached - 1, _EARLY_LAYERS + 1)
    return Resumption.SAME_PRINT if went_on else Resumption.ANOTHER_PRINT


def stood_still(job: PrintJob, report: RunReport, since: datetime) -> timedelta:
    """How much of the time since ``since`` this print cannot have printed in.

    The printer tells how far it is and how long that takes. Without both, all
    of the time may have been printing.
    """
    if report.printed_for is None:
        return timedelta(0)
    advanced = max(report.progress - job.progress, 0) + _PROGRESS_STEP
    printing = report.printed_for / report.progress * advanced * _QUIETEST_PROFILE
    away = ensure_utc(report.observed_at) - ensure_utc(since)
    return max(away - printing, timedelta(0))


def goes_on(job: PrintJob, report: RunReport) -> bool:
    """Whether the run on show is ``job``, still open, although only one has IDs."""
    ids = _ids(job)
    if (
        not report.bambu
        or job.state not in OBSERVED_ACTIVE_JOB_STATES
        or job.finished_at is not None
        or bool(ids) == bool(report.identity)
        or not _names_its_file(job, report)
    ):
        return False
    return job.id == report.watched_job_id or _too_far_for_a_new_print(job, report)


def _too_far_for_a_new_print(job: PrintJob, report: RunReport) -> bool:
    """Whether a print begun since ``job`` was last heard of could not be here.

    The printer's own remaining time says how long this much takes. Half of it
    leaves room for the fastest speed profile, 1.66 times the normal one.
    """
    if (
        not report.active
        or report.printed_for is None
        or (report.layer or 0) < (job.external_current_layer or 0)
    ):
        return False
    away = ensure_utc(report.observed_at) - ensure_utc(job.updated_at)
    return timedelta(0) <= away < report.printed_for / 2
