"""Record a printer report on the PrintJob it belongs to, in one transaction.

``run_matching`` decides which job a report is about. This module takes the
locks, reads the rows, acts on that decision and commits: the job's state and
measurements, its attempt, its released lease, its staged spool usage and its
notification either all land or none do.
"""

from __future__ import annotations

import math
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from printstash_core.printers.models import (
    telemetry_counter,
    telemetry_diameter,
    telemetry_number,
)
from sqlalchemy import ColumnElement, delete, or_, update
from sqlalchemy.orm import Mapped
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    DispatchResolution,
    NotificationEventType,
    OperatorGateState,
    Printer,
    PrinterDispatchLease,
    PrinterProvider,
    PrintJob,
    PrintJobState,
    PrintTelemetrySummary,
    ProductionAttempt,
)
from app.db.models.printing import ACTIVE_PRINT_STATE_PREDICATE
from app.db.models.types import MONITORING_PROVIDERS, PROVIDER_JOB_DISAPPEARED
from app.db.scopes import live
from app.db.session import SessionFactory
from app.db.transactions import begin_write
from app.modules.administration.runtime_config import auto_mark_known_good_enabled
from app.modules.analytics.jobs import nudge_projection
from app.modules.printing import (
    attempt_shares,
    direct_prints,
    dispatch_leases,
    estimated_consumption,
    failure_categories,
    feed_assignments,
    feed_changes,
    finish_photos,
    history_sync,
    interrupted_runs,
    needs_you,
    print_notices,
    print_results,
    production_attempts,
    production_costing,
    prusalink_endings,
    run_continuity,
    run_matching,
    sent_files,
    spool_consumption,
)
from app.modules.printing.attempt_shares import Counter
from app.modules.printing.costing import job_metadata
from app.modules.printing.dispatch_wake import wake_dispatch_after_commit
from app.modules.printing.expenses import jobs as settlement_jobs
from app.modules.printing.job_lifecycle import PRINT_JOB
from app.modules.printing.printer_reports import (
    BAMBU_ID_FIELDS,
    NO_ACTIVE_JOB_STATES,
    PRINT_COUNTER_FIELDS,
    bambu_identity,
    reported_duration,
    reported_float,
    reported_text,
    slice_facts,
)
from app.modules.printing.run_matching import (
    OBSERVED_ACTIVE_JOB_STATES,
    MatchDecision,
    Matched,
    NoMatch,
    PendingStart,
    RunReport,
    StartUnproven,
    Unanswered,
)
from app.modules.printing.spool_inventory import ledger
from app.modules.printing.spool_inventory import source as inventory_source
from app.modules.printing.spool_usage_windows import UsageEvidence
from app.modules.printing.start_evidence import RunAge, proves_own_run

from .unattributed import ensure_unattributed_artifact

logger = get_logger("app.modules.printing.printer_hub")

_JOBS_READ_AT_ONCE = 50
_COUNTERS_SETTLE = timedelta(minutes=1)
PAUSE_TAKES_EFFECT_S = 120.0

_JOB_STATES = {
    "printing": PrintJobState.PRINTING,
    "paused": PrintJobState.PAUSED,
    "complete": PrintJobState.COMPLETED,
    "cancelled": PrintJobState.CANCELLED,
    "cancelling": PrintJobState.CANCELLED,
    "error": PrintJobState.FAILED,
    "failed": PrintJobState.FAILED,
}
_FINISHED_JOB_STATES = (
    PrintJobState.COMPLETED,
    PrintJobState.CANCELLED,
    PrintJobState.FAILED,
)
_NAMELESS_ENDS = ("complete", "cancelled", "error")
_EXTERNAL_RUN_STATES = ("printing", "paused", "complete", "cancelled", "error")

_TERMINAL_EVENT: dict[PrintJobState, NotificationEventType] = {
    PrintJobState.COMPLETED: NotificationEventType.PRINT_COMPLETED,
    PrintJobState.FAILED: NotificationEventType.PRINT_FAILED,
    PrintJobState.CANCELLED: NotificationEventType.PRINT_CANCELLED,
}


@dataclass(frozen=True)
class ReconciledJob:
    active_job_id: int | None
    capture: tuple[int, str] | None
    consumption: spool_consumption.Completion | None = None
    pending_start: PendingStart | None = None


@dataclass(frozen=True)
class SyncWrite:
    """The last report this process recorded for a printer."""

    filename: str
    state: str
    written_at: float
    printed_out: bool


@dataclass
class RunMemory:
    """What this process last matched and recorded for each printer.

    It spares a lookup on repeated reports and proves that a run was watched
    on the current connection. The caller serializes reports per printer.
    """

    active_jobs: dict[int, tuple[str, int]] = field(default_factory=dict)
    last_writes: dict[int, SyncWrite] = field(default_factory=dict)
    pauses_asked: dict[int, float] = field(default_factory=dict)
    alone: dict[int, int] = field(default_factory=dict)

    def take_asked_pause(self, printer_id: int) -> bool:
        """Whether the pause just seen was pressed in PrintStash. It answers once."""
        asked = self.pauses_asked.pop(printer_id, None)
        return asked is not None and time.monotonic() - asked < PAUSE_TAKES_EFFECT_S

    def watched_job_id(self, printer_id: int) -> int | None:
        """The job last recorded as printing or paused under its own filename."""
        previous = self.last_writes.get(printer_id)
        cached = self.active_jobs.get(printer_id)
        if (
            previous is None
            or previous.state not in ("printing", "paused")
            or cached is None
            or previous.filename != cached[0]
        ):
            return None
        return cached[1]

    def saw_it_idle(self, printer_id: int) -> bool:
        """Whether this connection last heard that nothing was printing."""
        previous = self.last_writes.get(printer_id)
        return previous is not None and previous.state not in ("printing", "paused")

    def just_printed_out(self, printer_id: int, print_stats: dict[str, object]) -> bool:
        """Whether this report is the first to say every layer is done."""
        previous = self.last_writes.get(printer_id)
        return finish_photos.printed_out(print_stats) and not (
            previous is not None and previous.printed_out
        )

    def confirms_result(
        self, job: PrintJob, report: RunReport, *, filename_reported: bool
    ) -> bool:
        if job.state not in OBSERVED_ACTIVE_JOB_STATES:
            return False
        return (
            filename_reported and self.watched_job_id(report.printer_id) == job.id
        ) or report.run.corroborates(job)


def reconcile_run(
    session_factory: SessionFactory,
    memory: RunMemory,
    printer_id: int,
    ms_state: str,
    filename: str | None,
    progress: float,
    print_stats: dict[str, object],
    usage: UsageEvidence,
) -> ReconciledJob | None:
    """Reflect one normalized provider report onto the PrintJob it is about."""
    with session_factory.session() as session:
        begin_write(session, immediate=True)
        production_attempts.lock_printer(session, printer_id)
        if ms_state in NO_ACTIVE_JOB_STATES:
            _end_disappeared_jobs(session, memory, printer_id)
            return None
        watched = None
        if not filename:
            first_report = print_stats.get("_first_report")
            if ms_state in _NAMELESS_ENDS and isinstance(
                first_report, prusalink_endings.FirstReport
            ):
                watched = prusalink_endings.job_ended_in_gap(
                    session, printer_id, first_report
                )
                if watched is None:
                    _end_disappeared_jobs(session, memory, printer_id)
            else:
                watched = _watched_terminal_job(
                    session, memory, printer_id, ms_state, print_stats
                )
            if watched is None:
                return None
            filename = watched.remote_filename
            if ms_state != "complete":
                progress = watched.progress
        printer = session.get(Printer, printer_id)
        report = RunReport.from_print_stats(
            print_stats,
            printer_id=printer_id,
            provider=printer.provider if printer is not None else None,
            state=ms_state,
            filename=filename,
            observed_at=utcnow(),
            progress=progress,
            watched_job_id=memory.watched_job_id(printer_id),
        )
        if (
            watched is not None
            and report.provider is PrinterProvider.PRUSALINK
            and report.run.contradicts(watched)
        ):
            return None
        restored = _restore_disproved_start(session, report)
        renamed = watched is None and _adopt_reported_name(
            session, memory, report, reported_text(print_stats.get("short_filename"))
        )
        reconciled = _reconcile_report(
            session, memory, printer, report, watched, print_stats, progress, usage
        )
        absorbed = _absorb_former_record(
            session, memory, report, reported_text(print_stats.get("short_filename"))
        )
        if restored or renamed or absorbed:
            session.commit()
        return reconciled


def _absorb_former_record(
    session: Session, memory: RunMemory, report: RunReport, short_filename: str | None
) -> bool:
    """Retire the second record of a print that PrintStash sent and then captured.

    It could not match its own upload to the 8.3 name PrusaLink jobs used to have.
    """
    matched = memory.active_jobs.get(report.printer_id)
    if (
        report.provider is not PrinterProvider.PRUSALINK
        or short_filename is None
        or matched is None
        or matched[0] != report.filename
    ):
        return False
    duplicate = next(
        (
            job
            for job in PrinterJobs(session, report.printer_id).unfinished
            if job.id != matched[1]
            and job.source == "external"
            and job.remote_filename == short_filename
            and report.run.names(job)
        ),
        None,
    )
    if duplicate is None:
        return False
    now = utcnow()
    PRINT_JOB.enter(duplicate, PrintJobState.CANCELLED)
    duplicate.finished_at = duplicate.dedupe_absorbed_at = duplicate.updated_at = now
    duplicate.dedupe_survivor_id = matched[1]
    session.add(duplicate)
    production_attempts.record(session, duplicate)
    return True


def _adopt_reported_name(
    session: Session, memory: RunMemory, report: RunReport, short_filename: str | None
) -> bool:
    """Give a job recorded before an update the filename its printer now reports."""
    matched = memory.active_jobs.get(report.printer_id)
    if matched is not None and matched[0] == report.filename:
        return False
    job = run_matching.recorded_under_former_name(
        report,
        short_filename,
        PrinterJobs(session, report.printer_id),
        first_report=report.printer_id not in memory.last_writes,
    )
    if job is None:
        return False
    job.remote_filename = report.filename
    session.add(job)
    session.flush()
    return True


def _reconcile_report(
    session: Session,
    memory: RunMemory,
    printer: Printer | None,
    report: RunReport,
    watched: PrintJob | None,
    print_stats: dict[str, object],
    progress: float,
    usage: UsageEvidence,
) -> ReconciledJob | None:
    """Find the job a report is about, or open one, and record the report on it."""
    decision = (
        Matched(watched)
        if watched is not None
        else _match_report(session, memory, report)
    )
    if isinstance(decision, Unanswered):
        _name_unanswered_run(session, decision.job, report)
        _ask_history_for_outcome(session, memory, printer, report)
        return None
    if decision is NoMatch.AMBIGUOUS:
        return None
    if isinstance(decision, StartUnproven):
        return ReconciledJob(None, None, pending_start=decision.pending_start)
    job, pending_start = (
        (decision.job, decision.pending_start)
        if isinstance(decision, Matched)
        else (None, None)
    )
    if job is not None and _belongs_to_the_run_before(session, job, report):
        return None
    if (
        report.run.started_at is not None
        or job is None
        or job.state not in production_attempts.ACTIVE
    ) and production_attempts.replays_retired_run(
        session,
        report.printer_id,
        report.filename,
        report.provider_job_id or report.run.run_id,
        report.run.started_at,
        terminal=not report.active,
    ):
        return None

    if job is not None:
        assert job.id is not None
        job = production_attempts.lock_job(session, job.id)
        if (
            job is None
            or job.printer_id != report.printer_id
            or job.state is PrintJobState.QUEUED
        ):
            return None
    if report.provider in MONITORING_PROVIDERS and not report.active:
        if job is None:
            return None
        if job.source == "external" and not memory.confirms_result(
            job, report, filename_reported=watched is None
        ):
            return None
    if job is not None and (job.finished_at is not None or job.state in PRINT_JOB.ends):
        if watched is not None and run_matching.starts_after_unnamed_cancellation(
            job, report
        ):
            return None
        if run_matching.repeats_finished_run(job, report):
            if report.run.run_id is None and run_matching.cancelled_unnamed(job):
                _ask_history_for_outcome(session, memory, printer, report)
            _record_finished_run(
                session,
                job,
                report,
                print_stats,
                watched=memory.watched_job_id(report.printer_id) == job.id,
            )
            return None
        job = None
        memory.active_jobs.pop(report.printer_id, None)
    if job is None and report.bambu and report.active:
        interrupted = PrinterJobs(session, report.printer_id).last_ended()
        if interrupted is not None:
            match run_continuity.resumes(interrupted, report):
                case run_continuity.Resumption.NOT_SHOWN_YET:
                    return None
                case run_continuity.Resumption.SAME_PRINT:
                    job = _reopen(session, interrupted, report)
                case run_continuity.Resumption.ANOTHER_PRINT:
                    pass
    if (
        job is not None
        and job.state is PrintJobState.PRINTING
        and report.bambu
        and report.active
        and report.printer_id not in memory.last_writes
    ):
        production_costing.leave_out(
            job, run_continuity.stood_still(job, report, job.updated_at)
        )
    if job is None:
        if report.state not in _EXTERNAL_RUN_STATES:
            return None
        gone = production_attempts.last_run_outside_history(session, report.printer_id)
        if gone is not None and run_matching.repeats_run_outside_history(gone, report):
            return None
        if report.provider in MONITORING_PROVIDERS:
            _stage_disappeared_jobs(session, report.printer_id, superseded=True)
        job = interrupted_runs.resume(session, report) or _record_external_run(
            session, report, print_stats
        )
    assert job.id is not None
    job_id = job.id
    watched_live = memory.watched_job_id(report.printer_id) == job_id
    reconciled = _apply_report(
        session,
        job,
        printer,
        report,
        print_stats,
        progress,
        usage,
        pending_start=pending_start,
        watched_live=watched_live,
        saw_it_begin=memory.saw_it_idle(report.printer_id),
        printed_out=memory.just_printed_out(report.printer_id, print_stats),
        pause_asked=report.state == "paused"
        and memory.take_asked_pause(report.printer_id),
    )
    _end_replaced_jobs(session, memory, printer, report, job_id)
    memory.active_jobs[report.printer_id] = (report.filename, job_id)
    return reconciled


def _reopen(session: Session, vanished: PrintJob, report: RunReport) -> PrintJob:
    """Take back the end of a print its printer goes on with."""
    assert vanished.id is not None
    job = production_attempts.lock_job(session, vanished.id)
    assert job is not None
    stopped = run_continuity.stood_still(job, report, production_costing.last_seen(job))
    production_costing.leave_out(job, stopped)
    production_costing.forget_last_seen(job)
    job.finished_at = None
    job.finish_time_known = False
    job.actual_duration_s = None
    job.error = None
    production_costing.restore_launch_cost(job)
    session.exec(
        delete(PrintTelemetrySummary).where(
            col(PrintTelemetrySummary.print_job_id) == vanished.id
        )
    )
    job.operator_gate_state = OperatorGateState.NOT_REQUIRED
    return job


def _belongs_to_the_run_before(
    session: Session, job: PrintJob, report: RunReport
) -> bool:
    if not run_matching.may_show_the_run_before(job, report):
        return False
    metadata = job_metadata(session, job)
    return run_matching.too_soon_to_end(
        job, report, metadata.estimated_time_s if metadata is not None else None
    )


def _indexed_candidates(
    printer_id: int, column: Mapped[str | None], value: str
) -> ColumnElement[bool]:
    """Seek one key even if SQLite last analyzed an all-NULL identity index.

    An inclusive range with equal bounds matches exactly the supplied key.
    SQLite can still seek that range when it discounts equality on this index.
    """
    identifiers = (
        select(PrintJob.id, PrintJob.printer_id)
        .where(column.between(value, value))
        .cte()
        .prefix_with("MATERIALIZED", dialect="sqlite")
    )
    return col(PrintJob.id).in_(
        select(identifiers.c.id).where(identifiers.c.printer_id == printer_id)
    )


def _match_report(
    session: Session, memory: RunMemory, report: RunReport
) -> MatchDecision:
    def has_start_intent(job: PrintJob) -> bool:
        return dispatch_leases.has_start_intent(session, job, report.observed_at)

    cached = memory.active_jobs.get(report.printer_id)
    if cached is not None:
        cached_job = production_attempts.lock_job(session, cached[1])
        if cached_job is not None and run_matching.still_matches(
            cached_job, report, has_start_intent
        ):
            return Matched(cached_job)
    jobs = PrinterJobs(session, report.printer_id)
    eligible = (
        select(PrintJob)
        .where(
            col(PrintJob.state) != PrintJobState.QUEUED,
            col(PrintJob.hold_reason).is_(None),
            live(PrintJob),
        )
        .order_by(col(PrintJob.created_at).desc(), col(PrintJob.id).desc())
    )
    if report.run.run_id is not None:
        identity = _indexed_candidates(
            report.printer_id, col(PrintJob.provider_job_id), report.run.run_id
        )
        named = session.exec(eligible.where(identity)).all()
        job = run_matching.match_named_run(
            report,
            named,
            has_start_intent,
            unanswered=_unanswered_start(session, report.printer_id, jobs),
        )
        if job is not None:
            return Matched(job)
    now = utcnow()
    job = run_matching.match_typed_identity(report, jobs)
    if report.bambu and (job is None or job.finished_at is not None):
        job = next(
            (row for row in jobs.unfinished if run_continuity.goes_on(row, report)),
            job,
        )
    if job is None:
        job = next(
            (
                row
                for row in run_matching.unknown_outcomes_named_by(report, jobs, now=now)
                if dispatch_leases.settle_unknown(
                    session, row, DispatchResolution.REBOUND
                )
            ),
            None,
        )
    if job is not None:
        return Matched(job)
    return run_matching.match_run(
        report,
        jobs,
        has_start_intent,
        now=now,
        unanswered=_unanswered_start(session, report.printer_id, jobs),
    )


class PrinterJobs(run_matching.RecordedJobs):
    """Reads the printer's jobs from the database.

    Without planner statistics SQLite prefers an index that is already in
    order over a selective one, and then walks the whole history. So ``every``
    sorts what it read, and only ``newest`` asks the database for the order.
    The job it wants is usually the first, so that one is read on its own:
    looking for a second could search the rest of the history.
    """

    def __init__(self, session: Session, printer_id: int) -> None:
        self._session = session
        self._history = select(PrintJob).where(
            PrintJob.printer_id == printer_id,
            col(PrintJob.state) != PrintJobState.QUEUED,
            col(PrintJob.hold_reason).is_(None),
            live(PrintJob),
        )

    def every(self, condition: ColumnElement[bool]) -> Sequence[PrintJob]:
        return run_matching.newest_first(
            self._session.exec(self._history.where(condition))
        )

    def last_ended(self) -> PrintJob | None:
        """The job of the last run that ended, whenever it was queued.

        One that ended without a run says nothing: it left the queue or its
        upload failed. An unknown outcome may have run.
        """
        ran = (
            select(ProductionAttempt.id)
            .where(
                ProductionAttempt.job_id == PrintJob.id,
                col(ProductionAttempt.is_current),
            )
            .exists()
        )
        return self._session.exec(
            self._history.where(
                col(PrintJob.finished_at).is_not(None),
                ran | (col(PrintJob.error) == dispatch_leases.OUTCOME_UNKNOWN),
            )
            .order_by(
                col(PrintJob.finished_at).desc(),
                col(PrintJob.created_at).desc(),
                col(PrintJob.id).desc(),
            )
            .limit(1)
        ).first()

    def newest(self, condition: ColumnElement[bool]) -> Iterator[PrintJob]:
        matching = self._history.where(condition).order_by(
            col(PrintJob.created_at).desc(), col(PrintJob.id).desc()
        )
        latest = self._session.exec(matching.limit(1)).first()
        if latest is None:
            return
        yield latest
        with self._session.exec(
            matching.execution_options(yield_per=_JOBS_READ_AT_ONCE)
        ) as jobs:
            yield from (job for job in jobs if job is not latest)


def _unanswered_start(
    session: Session, printer_id: int, jobs: PrinterJobs
) -> PrintJob | None:
    """The job with an unknown outcome that still keeps the printer reserved."""
    lease = session.get(PrinterDispatchLease, printer_id)
    if lease is None:
        return None
    return next(
        (
            row
            for row in jobs.every(col(PrintJob.id) == lease.job_id)
            if row.id == lease.job_id and row.error == dispatch_leases.OUTCOME_UNKNOWN
        ),
        None,
    )


def _ask_history_for_outcome(
    session: Session, memory: RunMemory, printer: Printer | None, report: RunReport
) -> None:
    """Let the printer's own history settle a start whose answer is missing.

    Asked once when the print ends, not on each repeated report.
    """
    last = memory.last_writes.get(report.printer_id)
    if (
        printer is None
        or report.active
        or (
            last is not None
            and (last.filename, last.state) == (report.filename, report.state)
        )
    ):
        return
    if history_sync.request(session, printer):
        session.commit()


def _name_unanswered_run(session: Session, job: PrintJob, report: RunReport) -> None:
    """Remember the first run after a start whose answer was lost.

    That run is the start's own. Knowing its name, the next one is another
    print, and the printer's history can settle the job without any clock.
    """
    if (
        job.error != dispatch_leases.OUTCOME_UNKNOWN
        or job.provider_job_id is not None
        or job.provider_started_at is not None
        or report.age_for(job) is not RunAge.NEW
        or not _fill_run_identity(job, report, None)
    ):
        return
    session.add(job)
    session.commit()


def _name_finished_run(job: PrintJob, report: RunReport) -> bool:
    """Remember which run an operator closed, so the next one is told apart."""
    if (
        job.provider_job_id is not None
        or job.provider_started_at is not None
        or job.state not in _FINISHED_JOB_STATES
        or job.error == dispatch_leases.OUTCOME_UNKNOWN
        or (
            report.age_for(job) is not RunAge.NEW
            and not run_matching.confirms_cancelled_start(job, report)
        )
    ):
        return False
    return _fill_run_identity(job, report, None)


def _record_finished_run(
    session: Session,
    job: PrintJob,
    report: RunReport,
    print_stats: dict[str, object],
    *,
    watched: bool,
) -> None:
    """Keep what a print cancelled in PrintStash used, once its printer says so.

    The cancel already ended the job, freed the printer and held the bed. A
    cancelled print draws on no spool, so only the measurements and the cost
    that depends on them change.
    """
    named = _name_finished_run(job, report)
    measured = run_matching.ends_cancelled_run(
        job, report, watched=watched
    ) and _capture_job_measurements(
        session,
        job,
        print_stats,
        provider=report.provider,
        preserve_started_measurements=True,
    )
    if not named and not measured:
        return
    if measured:
        production_costing.finish_job_cost(job)
        job.updated_at = utcnow()
    session.add(job)
    attempt = production_attempts.record(session, job)
    if measured and attempt is not None:
        settlement_jobs.request(session, attempt)
    session.commit()
    if measured:
        nudge_projection()


def _watched_terminal_job(
    session: Session,
    memory: RunMemory,
    printer_id: int,
    ms_state: str,
    print_stats: dict[str, object],
) -> PrintJob | None:
    """The watched job an outcome without a filename or an identity is about."""
    if ms_state not in _NAMELESS_ENDS:
        return None
    job_id = memory.watched_job_id(printer_id)
    if job_id is None or bambu_identity(print_stats):
        return None
    return session.exec(
        select(PrintJob).where(
            PrintJob.id == job_id,
            PrintJob.printer_id == printer_id,
            or_(
                col(PrintJob.state).in_(OBSERVED_ACTIVE_JOB_STATES)
                & col(PrintJob.finished_at).is_(None),
                col(PrintJob.state) == PrintJobState.CANCELLED,
            ),
            col(PrintJob.dedupe_absorbed_at).is_(None),
            live(PrintJob),
        )
    ).first()


def _restore_disproved_start(session: Session, report: RunReport) -> bool:
    """Undo a provisional match once the run's start time rules its command out."""
    if (
        not report.moonraker
        or report.pending_start is None
        or report.run.started_at is None
    ):
        return False
    job_id, requested_at = report.pending_start
    pending = session.get(PrintJob, job_id)
    if (
        pending is None
        or pending.printer_id != report.printer_id
        or pending.remote_filename != report.filename
        or pending.start_requested_at != requested_at
        or proves_own_run(pending, report.run, before=report.observed_at)
    ):
        return False
    return _withdraw_provisional_start(session, pending, requested_at)


def _withdraw_provisional_start(
    session: Session, job: PrintJob, requested_at: datetime
) -> bool:
    """Retire provisional progress without touching an exact run or a retry."""
    return (
        session.exec(
            update(PrintJob)
            .where(
                col(PrintJob.id) == job.id,
                col(PrintJob.start_requested_at) == requested_at,
                col(PrintJob.start_confirmed_at).is_not(None),
                col(PrintJob.finished_at).is_(None),
                col(PrintJob.provider_job_id).is_(None),
                col(PrintJob.provider_started_at).is_(None),
                col(PrintJob.state).in_(OBSERVED_ACTIVE_JOB_STATES),
                live(PrintJob),
            )
            .values(
                state=PrintJobState.STARTED,
                started_at=PrintJob.start_confirmed_at,
                start_time_known=True,
                progress=0.0,
                updated_at=utcnow(),
            )
            .returning(col(PrintJob.id))
        ).scalar_one_or_none()
        is not None
    )


def _end_disappeared_jobs(session: Session, memory: RunMemory, printer_id: int) -> None:
    if _stage_disappeared_jobs(session, printer_id):
        wake_dispatch_after_commit(session)
        session.commit()
    memory.active_jobs.pop(printer_id, None)


def _end_replaced_jobs(
    session: Session,
    memory: RunMemory,
    printer: Printer | None,
    report: RunReport,
    job_id: int,
) -> None:
    """Close what was open when the printer turned out to print ``job_id``.

    A printer prints one thing at a time. Unless its history can say how the
    earlier print ended, nothing ever will. One report may arrive out of order, so
    the second one that names the print decides, once.
    """
    if (
        printer is None
        or not report.active
        or memory.active_jobs.get(report.printer_id) != (report.filename, job_id)
        or memory.alone.get(report.printer_id) == job_id
    ):
        return
    memory.alone[report.printer_id] = job_id
    if history_sync.can_tell(session, printer):
        return
    replaced = [
        job.id
        for job in PrinterJobs(session, report.printer_id).unfinished
        if job.id != job_id and not report.run.names(job)
    ]
    if replaced and _stage_disappeared_jobs(
        session, report.printer_id, replaced=replaced
    ):
        session.commit()


def _stage_disappeared_jobs(
    session: Session,
    printer_id: int,
    *,
    superseded: bool = False,
    replaced: Sequence[int | None] | None = None,
) -> bool:
    active = select(PrintJob).where(
        PrintJob.printer_id == printer_id,
        ACTIVE_PRINT_STATE_PREDICATE,
        col(PrintJob.state).in_(OBSERVED_ACTIVE_JOB_STATES),
        live(PrintJob),
    )
    if replaced is not None:
        active = active.where(col(PrintJob.id).in_(replaced))
    elif superseded:
        active = active.where(PrintJob.source == "external")
    interrupted = session.exec(
        active.order_by(col(PrintJob.id)).with_for_update()
    ).all()
    if not interrupted:
        return False
    dispatch_leases.lock_stock_settlement(session, interrupted)
    now = utcnow()
    printer = session.get(Printer, printer_id)
    monitored = printer is not None and printer.provider in MONITORING_PROVIDERS
    if monitored and printer is not None:
        history_sync.request(session, printer)
    for job in interrupted:
        PRINT_JOB.enter(job, PrintJobState.FAILED)
        job.error = PROVIDER_JOB_DISAPPEARED
        job.finished_at = now
        production_costing.remember_last_seen(job)
        job.updated_at = now
        production_costing.finish_job_cost(job)
        production_attempts.record(
            session,
            job,
            observed=True,
            end_observed=False,
            terminal_usage=True,
        )
        if replaced is None:
            dispatch_leases.hold_bed(session, job, printer, part_left=not superseded)
        session.add(job)
        assert job.id is not None
        dispatch_leases.release(session, job.id)
        if monitored and job.source == "external":
            continue
        print_notices.tell(session, NotificationEventType.PRINT_FAILED, job)
    return True


def _record_external_run(
    session: Session, report: RunReport, print_stats: dict[str, object]
) -> PrintJob:
    """Flush a run nobody dispatched for its ID, leaving the commit to its state."""
    sent = sent_files.printed(session, print_stats) if report.bambu else None
    file_id, model_id = (
        (sent.file_id, sent.model_id) if sent else ensure_unattributed_artifact(session)
    )
    job = PrintJob(
        printer_id=report.printer_id,
        file_id=file_id,
        model_id=model_id,
        remote_filename=report.filename,
        state=PrintJobState.STARTED,
        source="external",
        provider_job_id=report.provider_job_id or report.run.run_id,
        provider_started_at=report.run.started_at,
        artifact_evidence=sent_files.evidence(sent) if sent else "metadata_only",
    )
    session.add(job)
    session.flush()
    logger.info(
        "captured external print job %s on printer %s (state=%s)",
        report.filename,
        report.printer_id,
        report.state,
    )
    return job


def _apply_report(
    session: Session,
    job: PrintJob,
    printer: Printer | None,
    report: RunReport,
    print_stats: dict[str, object],
    progress: float,
    usage: UsageEvidence,
    *,
    pending_start: PendingStart | None,
    watched_live: bool,
    saw_it_begin: bool,
    printed_out: bool,
    pause_asked: bool,
) -> ReconciledJob:
    assert job.id is not None
    new_state = _JOB_STATES.get(report.state, job.state)
    if new_state in _FINISHED_JOB_STATES:
        dispatch_leases.lock_stock_settlement(session, [job])
    reached = feed_changes.RunPosition.of(job)
    changed = session.is_modified(job)
    last_seen = job.updated_at
    changed |= _fill_reported_fields(job, print_stats)
    changed |= direct_prints.observe(
        session,
        job,
        telemetry_counter(print_stats.get("_file_size")),
        slice_facts(print_stats),
    )
    changed |= _fill_run_identity(job, report, pending_start)
    capture = _request_capture(job, print_stats)
    changed |= capture is not None
    was_printing = job.state is PrintJobState.PRINTING
    changed |= _enter_state(session, job, new_state, printer, print_stats)
    if was_printing and new_state is PrintJobState.PAUSED:
        needs_you.paused(session, job, print_stats, asked=pause_asked)
    changed |= _advance_progress(job, new_state, progress, saw_it_begin=saw_it_begin)
    changed |= feed_changes.observe(session, job, print_stats)
    just_finished = new_state in _FINISHED_JOB_STATES and job.finished_at is None
    if just_finished:
        changed = True
        now = utcnow()
        told = None if watched_live else _counted_end(job, report)
        job.finished_at = (
            now if told is None else min(now, max(told, ensure_utc(last_seen)))
        )
        job.finish_time_known = watched_live or told == job.finished_at
        if job.finish_time_known:
            production_costing.forget_last_seen(job)
        else:
            production_costing.remember_last_seen(job)
        if new_state is PrintJobState.FAILED and job.dispatch_claimed_at is not None:
            job.retryable = True
    if report.moonraker and _began_just_now(job):
        changed |= attempt_shares.follow_restored_length(
            attempt_shares.before_current(session, [job.id]).get(job.id, []),
            {
                Counter.DURATION: report.total_duration,
                Counter.FILAMENT: report.filament_used_mm,
            },
        )
    local_roll = (
        job.spool_selection_target is not None
        and inventory_source.is_local_target(job.spool_selection_target)
    )
    if just_finished or (
        (job.production_rates is not None or local_roll)
        and (pending_start is None or job.provider_started_at is not None)
    ):
        previous_grams = job.filament_used_g
        changed |= _capture_job_measurements(
            session,
            job,
            print_stats,
            provider=report.provider,
            preserve_started_measurements=job.production_rates is not None,
        )
        if local_roll and (just_finished or previous_grams != job.filament_used_g):
            ledger.mark_changed(session)
    consumption = (
        _settle_finished_run(session, job, new_state, printer, print_stats, usage)
        if just_finished
        else None
    )
    if (
        printed_out
        and watched_live
        and new_state is PrintJobState.PRINTING
        and finish_photos.request(session, job, printer)
    ):
        changed = True
    if changed and not just_finished and job.state != PrintJobState.UPLOADING:
        dispatch_leases.release(session, job.id)
    if changed:
        _record_change(
            session,
            job,
            new_state,
            printer,
            print_stats,
            just_finished=just_finished,
            receipt_id=consumption.receipt_id if consumption else None,
            watched_live=watched_live,
            reached=reached.furthest(feed_changes.RunPosition.of(job)),
        )
        session.commit()
        if just_finished:
            nudge_projection()

    if (
        just_finished
        and new_state == PrintJobState.COMPLETED
        and job.source == "vault"
        and auto_mark_known_good_enabled(session)
    ):
        print_results.mark_known_good_if_eligible(session, job.file_id)

    return ReconciledJob(
        active_job_id=job.id if new_state in OBSERVED_ACTIVE_JOB_STATES else None,
        capture=capture,
        consumption=consumption.dispatch if consumption else None,
        pending_start=pending_start,
    )


def _counted_end(job: PrintJob, report: RunReport) -> datetime | None:
    """When a print that nobody watched ended, by the time its printer counted.

    Moonraker still tells how long the print took, pauses included. Counted from the
    start on this server's clock, it does not depend on the hour the printer shows.
    """
    if (
        not report.moonraker
        or job.started_at is None
        or report.total_duration is None
        or report.total_duration <= 0
    ):
        return None
    return ensure_utc(job.started_at) + timedelta(seconds=report.total_duration)


def _fill_reported_fields(job: PrintJob, print_stats: dict[str, object]) -> bool:
    """Copy what the printer says about the run without replacing a typed identity."""
    reported_fields = {
        **{
            name: reported_text(print_stats.get(name))
            for name in (
                "external_display_name",
                *BAMBU_ID_FIELDS,
                "external_profile_id",
                "external_gcode_file",
            )
        },
        **{
            name: telemetry_counter(print_stats.get(name))
            for name in PRINT_COUNTER_FIELDS
        },
        "external_nozzle_diameter": telemetry_diameter(
            print_stats.get("external_nozzle_diameter")
        ),
    }
    changed = False
    for field_name, value in reported_fields.items():
        if value is None:
            continue
        current = getattr(job, field_name)
        if field_name in BAMBU_ID_FIELDS:
            current_text = reported_text(current)
            if current_text not in (None, "0") and current_text != value:
                continue
        if current != value:
            setattr(job, field_name, value)
            changed = True
    return changed


def _forget_lost_ids(job: PrintJob, report: RunReport) -> bool:
    """Leave a print the printer no longer names to be known by its file.

    A print PrintStash sent is found by its file with its IDs in place.
    """
    if (
        not report.bambu
        or not report.active
        or report.identity
        or job.source != "external"
        or not bambu_identity(job)
    ):
        return False
    for name in BAMBU_ID_FIELDS:
        setattr(job, name, None)
    job.provider_job_id = None
    return True


def _fill_run_identity(
    job: PrintJob, report: RunReport, pending_start: PendingStart | None
) -> bool:
    changed = _forget_lost_ids(job, report)
    provider_job_id = report.provider_job_id
    if provider_job_id and job.provider_job_id != provider_job_id:
        job.provider_job_id = provider_job_id
        changed = True
    run = report.run
    if pending_start is None or (run.run_id is not None and run.started_at is not None):
        if run.run_id is not None and job.provider_job_id is None:
            job.provider_job_id = run.run_id
            changed = True
        if run.started_at is not None and job.provider_started_at is None:
            job.provider_started_at = run.started_at
            changed = True
    return changed


def _request_capture(
    job: PrintJob, print_stats: dict[str, object]
) -> tuple[int, str] | None:
    """Mark an external run's file for capture and name where the printer keeps it."""
    capture_path = reported_text(
        print_stats.get("external_artifact_path")
        or print_stats.get("external_gcode_file")
    )
    if (
        job.source != "external"
        or not capture_path
        or print_stats.get("_capture_available") is not True
        or job.artifact_evidence not in ("metadata_only", "capture_failed")
        or (
            job.artifact_evidence == "capture_failed"
            and not print_stats.get("external_artifact_path")
        )
    ):
        return None
    job.artifact_evidence = "capture_pending"
    job.artifact_capture_error = None
    job.artifact_capture_error_code = None
    job.artifact_capture_error_message = None
    assert job.id is not None
    return job.id, capture_path


def _enter_state(
    session: Session,
    job: PrintJob,
    new_state: PrintJobState,
    printer: Printer | None,
    print_stats: dict[str, object],
) -> bool:
    if new_state == job.state:
        return False
    assert job.id is not None
    if new_state == PrintJobState.FAILED:
        category = failure_categories.from_provider(
            printer.provider if printer is not None else None, print_stats
        )
        failure_categories.set_failure_category(session, job.id, category)
    elif job.state == PrintJobState.FAILED:
        failure_categories.clear_failure_category(session, job.id)
    PRINT_JOB.enter(job, new_state)
    return True


def _advance_progress(
    job: PrintJob, new_state: PrintJobState, progress: float, *, saw_it_begin: bool
) -> bool:
    changed = False
    if (
        new_state in (PrintJobState.FAILED, PrintJobState.CANCELLED)
        and not 0 < progress < 1
    ):
        progress = job.progress
    if new_state is PrintJobState.COMPLETED:
        progress = 1.0
    if abs(progress - job.progress) > 1e-3:
        job.progress = progress
        changed = True
    if new_state in OBSERVED_ACTIVE_JOB_STATES and job.started_at is None:
        job.started_at = utcnow()
        job.start_time_known = saw_it_begin
        changed = True
    return changed


def _began_just_now(job: PrintJob) -> bool:
    """Whether a printer may still be restoring its counters after a power cut."""
    return (
        job.started_at is not None
        and ensure_utc(utcnow()) - ensure_utc(job.started_at) < _COUNTERS_SETTLE
    )


def _capture_job_measurements(
    session: Session,
    job: PrintJob,
    print_stats: dict[str, object],
    *,
    provider: PrinterProvider | None,
    preserve_started_measurements: bool,
) -> bool:
    duration = reported_duration(print_stats.get("total_duration"))
    if duration is None:
        duration = reported_duration(print_stats.get("print_duration"))
    sample = print_stats.get("filament_used")
    used_mm = reported_float(sample) if not isinstance(sample, bool) else None
    changed = False
    assert job.id is not None
    earlier = (
        attempt_shares.before_current(session, [job.id]).get(job.id, [])
        if provider is PrinterProvider.MOONRAKER
        else []
    )
    if duration is not None:
        seconds = int(
            attempt_shares.whole_print(earlier, Counter.DURATION, int(duration))
        )
        if preserve_started_measurements and job.actual_duration_s is not None:
            seconds = max(seconds, job.actual_duration_s)
        if seconds != job.actual_duration_s:
            job.actual_duration_s = seconds
            changed = True
    if used_mm is not None and math.isfinite(used_mm) and used_mm >= 0:
        used_mm = attempt_shares.whole_print(earlier, Counter.FILAMENT, used_mm)
        if preserve_started_measurements and job.filament_used_mm is not None:
            used_mm = max(used_mm, job.filament_used_mm)
        if used_mm != job.filament_used_mm:
            job.filament_used_mm = used_mm
            if provider is PrinterProvider.CREALITY_LAN:
                return True
            basis = (
                print_results.filament_mass_basis(session, job) if used_mm > 0 else None
            )
            job.filament_used_g = (
                0.0
                if used_mm == 0
                else basis.grams(used_mm)
                if basis is not None
                else None
            )
            changed = True
    return changed


def _settle_finished_run(
    session: Session,
    job: PrintJob,
    new_state: PrintJobState,
    printer: Printer | None,
    print_stats: dict[str, object],
    usage: UsageEvidence,
) -> spool_consumption.StagedCompletion | None:
    """Free the printer's lease, then fix the finished run's usage and cost."""
    assert job.id is not None
    dispatch_leases.release(session, job.id)
    staged = None
    if new_state == PrintJobState.COMPLETED and printer is not None:
        staged = spool_consumption.stage_completion(
            session, job, printer, usage.measured, observed=usage.observed
        )
    production_costing.finish_job_cost(job)
    if job.plate_index is not None and isinstance(
        rfid := print_stats.get("_bambu_rfid"), dict
    ):
        feed_assignments.record_usage(session, job.id, rfid)
    if new_state == PrintJobState.COMPLETED:
        reported_slicer_g = (
            telemetry_number(print_stats.get("slicer_filament_g"))
            if printer is not None
            and printer.provider
            in {PrinterProvider.PRUSALINK, PrinterProvider.FLASHFORGE}
            else None
        )
        (
            job.filament_g_effective,
            job.cost,
        ) = print_results.resolve_completion_cost(
            session, job, reported_slicer_g=reported_slicer_g
        )
    dispatch_leases.hold_bed(
        session,
        job,
        session.get(Printer, job.printer_id),
        part_left=job.started_at is not None,
    )
    needs_you.bed_occupied(session, job)
    return staged


def _record_change(
    session: Session,
    job: PrintJob,
    new_state: PrintJobState,
    printer: Printer | None,
    print_stats: dict[str, object],
    *,
    just_finished: bool,
    receipt_id: int | None,
    watched_live: bool,
    reached: feed_changes.RunPosition,
) -> None:
    """Stage the attempt, the history request and the notice of a changed job."""
    job.updated_at = utcnow()
    if new_state == PrintJobState.FAILED:
        job.error = reported_text(print_stats.get("message"))
    session.add(job)
    production = production_attempts.record(
        session,
        job,
        observed=True,
        end_observed=just_finished,
        terminal_usage=just_finished,
        terminal_filament_mm=telemetry_number(print_stats.get("filament_used"))
        if just_finished
        else None,
        receipt_id=receipt_id,
    )
    if not just_finished:
        return
    estimated_consumption.stage(session, job, printer, production, reached)
    if printer is not None:
        history_sync.request(session, printer)
    event_type = _TERMINAL_EVENT.get(new_state)
    if event_type is not None:
        print_notices.tell(
            session,
            event_type,
            job,
            photo_owed=watched_live and finish_photos.request(session, job, printer),
        )
    if (
        new_state != PrintJobState.COMPLETED
        and printer is not None
        and printer.provider is PrinterProvider.MOONRAKER
    ):
        assert job.id is not None
        spool_consumption.discard_start(session, job.id)
