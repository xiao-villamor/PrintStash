"""Tell the run a start produced from the run its printer already had.

Two runs of one file look alike, and a clock comparison cannot separate them:
a printer whose clock is slow reports its genuine run as older than the
command. So PrintStash asks the printer for its newest run just before the
command and keeps the answer on the job. The start's own run is the first one
after that. Live reports, the printer's history and spool accounting all use
this rule, with or without a verified spool, and both readings come from the
printer itself.

Without that answer only times are left. They compare the printer's clock with
this server's, so they are weaker, and :class:`RunAge` says so.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta
from enum import Enum

from printstash_core.printers import LastRun, PrinterSnapshot, ProviderError

from app.core.time import ensure_utc
from app.db.models import PrintJob
from app.modules.printing.dispatch_leases import START_OBSERVATION_MAX_AGE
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
CLOCK_ERROR_LIMIT = timedelta(days=1)
"""How far ahead a printer's clock can be and still name its own run.

A start produces its run at once, so a run that began later than this is
another print, however wrong the clock. A clock set to the wrong time zone, the
usual error, is ahead by 14 hours at most.
"""
_LAST_RUN_DEADLINE_S = 5.0
"""All the time a printer has to name its last run.

A working Moonraker or PrusaLink answers its two requests well within a second,
and a loaded one within a few. Queued starts are sent one after another, so the
other printers wait for this answer.
"""
_MOONRAKER_ID = re.compile("[0-9A-F]{6,8}")
_IDLE_STATES = frozenset({"standby", "ready", "idle"})


class RunAge(Enum):
    """How a reported run relates to the start a job sent."""

    PREVIOUS = "previous"
    """A run the printer already had: proven by the printer."""
    LATER = "later"
    """Begun so long after the start that it is another print on any clock."""
    LOOKS_PREVIOUS = "looks_previous"
    """Older by the clocks, which a slow printer clock also produces."""
    UNKNOWN = "unknown"
    LOOKS_NEW = "looks_new"
    """Newer by the clocks, which a fast printer clock also produces."""
    NEW = "new"
    """Not the run the printer already had: proven by the printer."""

    @property
    def another(self) -> bool:
        """Whether the run is certainly not the one the start produced."""
        return self in (RunAge.PREVIOUS, RunAge.LATER)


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
    """Ask for the newest run, or None when the printer does not say in time.

    What no answer means for the start is decided in ``dispatch_readiness``.
    """
    try:
        async with asyncio.timeout(_LAST_RUN_DEADLINE_S):
            if isinstance(provider, LastRunClient):
                return await provider.last_run()
            if not isinstance(provider, StatusClient):
                return None
            snapshot = await query_dispatch_snapshot(provider)
    except ProviderError, TimeoutError:
        return None
    return None if snapshot is None else run_shown_by(snapshot)


def last_run_before(job: PrintJob) -> LastRun | None:
    """The run ``job``'s printer had when its start was sent, if it said so."""
    if job.start_requested_at is None or job.last_run_before_start is None:
        return None
    return LastRun(**job.last_run_before_start)


def _began_too_late(job: PrintJob, began: datetime | None) -> bool:
    return (
        job.start_requested_at is not None
        and began is not None
        and began - _naive(job.start_requested_at) > CLOCK_ERROR_LIMIT
    )


def _naive(moment: datetime) -> datetime:
    return ensure_utc(moment).replace(tzinfo=None)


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
    another run, even while the report still carries part of the old identity.
    A report with the whole old identity is a late one about the old run.
    A run in progress began its elapsed time ago, whatever the printer's clock says.
    """
    began = run.started_at
    if active and total_duration is not None:
        began = _naive(observed_at) - timedelta(seconds=total_duration)
    if _began_too_late(job, began):
        return RunAge.LATER
    before = last_run_before(job)
    if before is not None:
        rested = before.state in _IDLE_STATES
        finished = before.state in TERMINAL_REPORT_STATES
        same = _compare_identity(before, run)
        whole = None not in (before.run_id, before.started_at, run.run_id)
        if active and (rested or finished) and not (same and whole):
            return RunAge.NEW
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


def runs_since(before: LastRun, run_id: str | None) -> int | None:
    """How many runs after ``before`` Moonraker gave this ID, if it was after.

    It counts its history jobs, so their order survives a change of the
    printer's clock. It uses a number again only when the newest jobs were
    deleted, so an ID that is not higher proves nothing.
    """
    if (
        before.run_id is None
        or run_id is None
        or not _MOONRAKER_ID.fullmatch(before.run_id)
        or not _MOONRAKER_ID.fullmatch(run_id)
    ):
        return None
    later = int(run_id, 16) - int(before.run_id, 16)
    return later if later > 0 else None


def recorded_run_age(job: PrintJob, run: ReportedRun) -> RunAge:
    """Place a run from the printer's own history before or after ``job``'s start.

    A history also holds runs older than the last one, so a different identity
    proves nothing here. A count of the printer's runs orders them whatever its
    clock says. Failing that, both starts come from that clock, and their order
    survives any error in it but not a correction between them.
    """
    if _began_too_late(job, run.started_at):
        return RunAge.LATER
    before = last_run_before(job)
    if before is None:
        return RunAge.UNKNOWN
    if before.history_empty or runs_since(before, run.run_id) is not None:
        return RunAge.NEW
    if _compare_identity(before, run):
        return RunAge.PREVIOUS
    before_start = epoch_instant(before.started_at)
    if before_start is None or run.started_at is None:
        return RunAge.UNKNOWN
    return RunAge.NEW if run.started_at > before_start else RunAge.PREVIOUS


def proves_own_run(job: PrintJob, run: ReportedRun, *, before: datetime) -> bool:
    """Whether ``run`` is certain enough to draw on the spool ``job`` reserved.

    The printer's own evidence decides. Without it both clocks must agree that
    the run began within a minute after the command.
    """
    if job.start_requested_at is None or run.started_at is None:
        return False
    age = recorded_run_age(job, run)
    if age is not RunAge.UNKNOWN:
        return age is RunAge.NEW
    reported = ensure_utc(run.started_at)
    waited = reported - ensure_utc(job.start_requested_at)
    return timedelta(0) <= waited <= START_OBSERVATION_MAX_AGE and (
        reported <= ensure_utc(before)
    )


def confirmed_start_owns_run(job: PrintJob, run: ReportedRun) -> bool:
    """Whether a finished job's acknowledged start is proven to have made ``run``."""
    requested_at = job.start_requested_at
    confirmed_at = job.start_confirmed_at
    finished_at = job.finished_at
    return (
        requested_at is not None
        and confirmed_at is not None
        and finished_at is not None
        and ensure_utc(requested_at)
        <= ensure_utc(confirmed_at)
        <= ensure_utc(finished_at)
        and proves_own_run(job, run, before=finished_at)
    )
