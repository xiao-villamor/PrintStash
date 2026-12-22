"""Tell the run a start produced from the run its printer already had.

Two runs of one file look alike, and a clock comparison cannot separate them:
a printer whose clock is slow reports its genuine run as older than the
command. So PrintStash asks the printer for its newest run just before the
command and keeps the answer on the job. Whatever the printer reports later is
that same run or another one, and both readings come from the printer itself.

Without that answer only times are left. They compare the printer's clock with
this server's, so they are weaker, and :class:`RunAge` says so.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import Enum

from printstash_core.printers import LastRun, PrinterSnapshot, ProviderError

from app.core.time import ensure_utc
from app.db.models import PrintJob
from app.modules.printing.printer_provider import (
    LastRunClient,
    StatusClient,
    query_dispatch_snapshot,
)
from app.modules.printing.printer_reports import (
    CLOCK_TOLERANCE,
    TERMINAL_REPORT_STATES,
    ReportedRun,
    epoch_instant,
)

_SAME_START = timedelta(seconds=2)
_IDLE_STATES = frozenset({"standby", "ready", "idle"})


class RunAge(Enum):
    """How a reported run relates to the start a job sent."""

    PREVIOUS = "previous"
    """The run the printer already had: proven by the printer."""
    LOOKS_PREVIOUS = "looks_previous"
    """Older by the clocks, which a slow printer clock also produces."""
    UNKNOWN = "unknown"
    LOOKS_NEW = "looks_new"
    """Newer by the clocks, which a fast printer clock also produces."""
    NEW = "new"
    """Not the run the printer already had: proven by the printer."""


def run_shown_by(snapshot: PrinterSnapshot) -> LastRun:
    """The newest run as the printer's own status shows it."""
    shown = snapshot.print
    return LastRun(
        state=shown.state.lower() if shown.state else None,
        filename=shown.filename or None,
        run_id=shown.run_id,
        started_at=shown.run_started_at,
    )


async def observe_last_run(provider: object) -> LastRun | None:
    """Ask for the newest run, or None when the printer does not say.

    The answer is evidence and never permission: a printer that cannot give it
    still receives the start.
    """
    try:
        if isinstance(provider, LastRunClient):
            return await provider.last_run()
        if not isinstance(provider, StatusClient):
            return None
        snapshot = await query_dispatch_snapshot(provider)
    except ProviderError:
        return None
    return None if snapshot is None else run_shown_by(snapshot)


def last_run_before(job: PrintJob) -> LastRun | None:
    """The run ``job``'s printer had when its start was sent, if it said so."""
    if job.start_requested_at is None or job.last_run_before_start is None:
        return None
    return LastRun(**job.last_run_before_start)


def _compare_identity(before: LastRun, run: ReportedRun) -> bool | None:
    """Whether ``run`` is the run in ``before``; None when they share no field."""
    if before.run_id is not None and run.run_id is not None:
        if before.run_id != run.run_id:
            return False
        if before.started_at is None or run.started_at is None:
            return True
    before_start = epoch_instant(before.started_at)
    if before_start is None or run.started_at is None:
        return None
    return abs(run.started_at - before_start) <= _SAME_START


def reported_run_age(
    job: PrintJob,
    run: ReportedRun,
    *,
    state: str,
    filename: str,
    active: bool,
    total_duration: float | None,
    observed_at: datetime,
) -> RunAge:
    """Place the run a live report describes before or after ``job``'s start.

    A live report describes the printer's newest run, so any run other than the
    one it had is new. A printer that was not printing and now is has begun
    another run, whatever identity the report still carries.
    """
    before = last_run_before(job)
    if before is not None:
        rested = before.state in _IDLE_STATES
        finished = before.state in TERMINAL_REPORT_STATES
        if active and (rested or finished):
            return RunAge.NEW
        same = _compare_identity(before, run)
        if same is not None:
            return RunAge.PREVIOUS if same else RunAge.NEW
        if state in TERMINAL_REPORT_STATES and (
            rested or (finished and before.filename not in (None, filename))
        ):
            return RunAge.NEW
    return _age_by_clocks(
        job,
        run,
        active=active,
        total_duration=total_duration,
        observed_at=observed_at,
    )


def _age_by_clocks(
    job: PrintJob,
    run: ReportedRun,
    *,
    active: bool,
    total_duration: float | None,
    observed_at: datetime,
) -> RunAge:
    """Weigh the run's times against the command.

    A run in progress began its elapsed time ago, which needs no printer clock.
    A finished one ended at its start plus its duration, and a run that ended
    after the command cannot be the one before it. A start alone is the weakest:
    it only speaks when it is clearly earlier.
    """
    if job.start_requested_at is None:
        return RunAge.UNKNOWN
    requested = ensure_utc(job.start_requested_at)
    if active and total_duration is not None:
        began = ensure_utc(observed_at) - timedelta(seconds=total_duration)
        if requested - began > CLOCK_TOLERANCE:
            return RunAge.LOOKS_PREVIOUS
        return RunAge.LOOKS_NEW
    if run.started_at is None:
        return RunAge.UNKNOWN
    started = ensure_utc(run.started_at)
    if not active and total_duration is not None:
        ended = started + timedelta(seconds=total_duration)
        return RunAge.LOOKS_PREVIOUS if ended < requested else RunAge.LOOKS_NEW
    if requested - started > CLOCK_TOLERANCE:
        return RunAge.LOOKS_PREVIOUS
    return RunAge.UNKNOWN


def recorded_run_age(job: PrintJob, run: ReportedRun) -> RunAge:
    """Place a run from the printer's own history before or after ``job``'s start.

    A history also holds runs older than the last one, so a different identity
    proves nothing here. Both starts come from the printer's clock, and their
    order survives any error in it.
    """
    before = last_run_before(job)
    if before is None:
        return RunAge.UNKNOWN
    if before.history_empty:
        return RunAge.NEW
    if _compare_identity(before, run):
        return RunAge.PREVIOUS
    before_start = epoch_instant(before.started_at)
    if before_start is None or run.started_at is None:
        return RunAge.UNKNOWN
    return RunAge.NEW if run.started_at > before_start else RunAge.PREVIOUS
