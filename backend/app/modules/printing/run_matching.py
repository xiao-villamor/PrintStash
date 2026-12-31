"""Decide which recorded PrintJob a printer report is about.

A report rarely names its job. It carries a filename, sometimes a run ID or a
start time, sometimes typed Bambu identities. The functions here compare that
evidence with recorded jobs and answer with a ``MatchDecision``. They write
nothing: ``run_reconciliation`` is the only place that acts on the answer.

A printer's history can hold tens of thousands of jobs, and a finished print is
reported every few seconds until the next one. So each rule asks
:class:`RecordedJobs` only for the jobs it could accept, with a condition beside
the rule itself. The condition may let through more than the rule accepts, never
less: the rule still decides on every row.

Whether an uploading job holds a live start intent is also read on demand. The
caller supplies it as ``has_start_intent`` because it is a query that most
reports never need.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from functools import cached_property
from itertools import takewhile
from typing import Any

from printstash_core.printers.models import telemetry_counter, telemetry_number
from sqlalchemy import ColumnElement, and_, or_, true
from sqlmodel import col

from app.core.time import ensure_utc
from app.db.models import (
    PrinterProvider,
    PrintJob,
    PrintJobState,
    ProductionAttempt,
)
from app.db.models.printing import ACTIVE_PRINT_STATE_PREDICATE
from app.db.models.types import PROVIDER_JOB_DISAPPEARED
from app.modules.printing import dispatch_leases
from app.modules.printing.dispatch_leases import NEXT_RUN_NAMED_FOR
from app.modules.printing.printer_reports import (
    CLOCK_TOLERANCE,
    TERMINAL_REPORT_STATES,
    ReportedRun,
    bambu_identity,
    reported_duration,
    reported_text,
)
from app.modules.printing.start_evidence import (
    RunAge,
    confirmed_start_owns_run,
    last_run_before,
    proves_own_run,
    recorded_run_age,
    reported_run_age,
)

OBSERVED_ACTIVE_JOB_STATES = (PrintJobState.PRINTING, PrintJobState.PAUSED)
_ACTIVE_REPORT_STATES = ("printing", "paused")
_RESTING_STATES = ("standby", "idle", "ready")
_UNFINISHED_JOB_STATES = (
    PrintJobState.UPLOADING,
    PrintJobState.STARTED,
    *OBSERVED_ACTIVE_JOB_STATES,
)

_CANCEL_CARRIED_OUT_WITHIN = timedelta(minutes=10)
_LATE_STATUS_WITHIN = timedelta(minutes=1)
_REPORT_DELAY = timedelta(seconds=5)

PendingStart = tuple[int, datetime]
StartIntent = Callable[[PrintJob], bool]


class RecordedJobs(ABC):
    """One printer's live, dispatched jobs, read as the rules ask for them."""

    @abstractmethod
    def every(self, condition: ColumnElement[bool]) -> Sequence[PrintJob]:
        """All that satisfy a condition few jobs do, newest first."""

    @abstractmethod
    def newest(self, condition: ColumnElement[bool]) -> Iterator[PrintJob]:
        """Those that satisfy ``condition``, newest first, read as they are taken."""

    @cached_property
    def unfinished(self) -> Sequence[PrintJob]:
        """The jobs no outcome closed yet.

        Rules read them before any finished job. Another writer only moves a
        job from here to there, so one that ends meanwhile is not overlooked.
        """
        return self.every(and_(ACTIVE_PRINT_STATE_PREDICATE))


def newest_first(jobs: Iterable[PrintJob]) -> list[PrintJob]:
    return sorted(jobs, key=lambda job: (job.created_at, job.id), reverse=True)


def _reported_length(value: object) -> float | None:
    millimetres = telemetry_number(value)
    return millimetres if millimetres is not None and millimetres >= 0 else None


def _printed_for(progress: float, remaining_minutes: object) -> timedelta | None:
    """How long the shown part of a print takes, by the printer's own estimate."""
    remaining = telemetry_counter(remaining_minutes)
    if not remaining or not 0 < progress < 1:
        return None
    return timedelta(minutes=remaining) * (progress / (1 - progress))


@dataclass(frozen=True)
class RunReport:
    """What one provider report says about the run on a printer.

    ``run`` drops the provider's run ID when the report carries typed Bambu
    identities, which then decide alone. ``pending_start`` names the command
    this connection provisionally tied to the run before its identity arrived.
    ``rested_at`` is when this connection last reported that no print was running.
    ``began_by`` is the latest the running print can have begun, by the printer's own
    elapsed time and the server's clock.
    ``first_layer`` is the first layer of a run this connection saw begin, 0
    until it prints one. ``watched_job_id`` is the job it was printing until now.
    """

    printer_id: int
    provider: PrinterProvider | None
    state: str
    filename: str
    run: ReportedRun
    identity: dict[str, str]
    cache_path: object
    total_duration: float | None
    filament_used_mm: float | None
    observed_at: datetime
    pending_start: PendingStart | None
    pending_invalidated: bool
    pending_terminal: bool
    resume_active: bool
    rested_at: datetime | None
    began_by: datetime | None
    first_seen_over: bool
    display_name: str | None
    layer: int | None
    first_layer: int | None
    progress: float
    printed_for: timedelta | None
    watched_job_id: int | None

    @classmethod
    def from_print_stats(
        cls,
        print_stats: dict[str, Any],
        *,
        printer_id: int,
        provider: PrinterProvider | None,
        state: str,
        filename: str,
        observed_at: datetime,
        progress: float = 0.0,
        watched_job_id: int | None = None,
    ) -> RunReport:
        identity = bambu_identity(print_stats)
        run = ReportedRun.from_print_stats(print_stats)
        return cls(
            printer_id=printer_id,
            provider=provider,
            state=state,
            filename=filename,
            run=ReportedRun(None, run.started_at) if identity else run,
            identity=identity,
            cache_path=print_stats.get("external_gcode_file"),
            total_duration=reported_duration(print_stats.get("total_duration")),
            filament_used_mm=_reported_length(print_stats.get("filament_used")),
            observed_at=observed_at,
            pending_start=print_stats.get("_moonraker_pending_start"),
            pending_invalidated=print_stats.get("_moonraker_pending_invalidated")
            is True,
            pending_terminal=print_stats.get("_moonraker_pending_terminal") is True,
            resume_active=print_stats.get("_moonraker_resume_active") is True,
            rested_at=print_stats.get("_moonraker_rested_at"),
            began_by=print_stats.get("_moonraker_began_by"),
            first_seen_over=print_stats.get("run_first_seen_over") is True,
            display_name=reported_text(print_stats.get("external_display_name")),
            layer=telemetry_counter(print_stats.get("external_current_layer")),
            first_layer=telemetry_counter(print_stats.get("run_first_layer")),
            progress=progress,
            printed_for=_printed_for(progress, print_stats.get("remaining_minutes")),
            watched_job_id=watched_job_id,
        )

    @property
    def moonraker(self) -> bool:
        return self.provider is PrinterProvider.MOONRAKER

    @property
    def bambu(self) -> bool:
        return self.provider is PrinterProvider.BAMBU_LAN

    @property
    def active(self) -> bool:
        return self.state in _ACTIVE_REPORT_STATES

    @property
    def provider_job_id(self) -> str | None:
        """The most specific typed Bambu identity: task, then subtask, then project."""
        return next(iter(self.identity.values()), None)

    def age_for(self, job: PrintJob) -> RunAge:
        """Where the reported run stands against the start ``job`` sent."""
        return reported_run_age(
            job,
            self.run,
            state=self.state,
            filename=self.filename,
            active=self.active,
            total_duration=self.total_duration,
            observed_at=self.observed_at,
        )


@dataclass(frozen=True)
class Matched:
    """The report is about ``job``, provisionally while ``pending_start`` is set."""

    job: PrintJob
    pending_start: PendingStart | None = None


@dataclass(frozen=True)
class StartUnproven:
    """The report may be the start of an upload whose command is unconfirmed."""

    pending_start: PendingStart


@dataclass(frozen=True)
class Unanswered:
    """The run may belong to ``job``, whose start got no answer.

    Recording it elsewhere would count it twice.
    """

    job: PrintJob


class NoMatch(Enum):
    """Why no recorded job was chosen: none fits, or more than one could."""

    UNRECORDED = "unrecorded"
    AMBIGUOUS = "ambiguous"


MatchDecision = Matched | StartUnproven | Unanswered | NoMatch


def _requires_moonraker_admission(job: PrintJob) -> bool:
    return job.spool_selection_target is not None


def _can_match_moonraker_job(
    job: PrintJob, report: RunReport, has_start_intent: StartIntent
) -> bool:
    reported, now = report.run, report.observed_at
    if _requires_moonraker_admission(job):
        if job.provider_job_id is not None and job.provider_started_at is not None:
            return reported.started_at in (None, job.provider_started_at)
        if (
            reported.run_id is None
            or reported.started_at is None
            or not proves_own_run(job, reported, before=now)
        ):
            return False
        if report.state in TERMINAL_REPORT_STATES:
            return job.start_confirmed_at is not None
        if not report.active or not dispatch_leases.fresh_start_request(job, now):
            return False
        if job.state is PrintJobState.STARTED:
            return job.start_confirmed_at is not None
    if job.state is not PrintJobState.UPLOADING:
        return True
    return (report.active and has_start_intent(job)) or (
        not _requires_moonraker_admission(job) and report.age_for(job) is RunAge.NEW
    )


def _admits(job: PrintJob, report: RunReport, has_start_intent: StartIntent) -> bool:
    return not report.moonraker or _can_match_moonraker_job(
        job, report, has_start_intent
    )


def _belongs_to_older_run(job: PrintJob, report: RunReport) -> bool:
    """Whether the reported run is the one the printer had before ``job``'s start.

    The printer's own evidence decides. Clocks alone do not outweigh what the
    printer is doing: one that accepted the start and is printing now is
    printing that start, and the run's own start is recorded from then on. A
    result that repeats what the printer already showed proves nothing while
    the answer is pending, so it waits for the answer.
    """
    if job.state not in (PrintJobState.UPLOADING, PrintJobState.STARTED):
        return False
    age = report.age_for(job)
    if age is RunAge.UNKNOWN and job.state is PrintJobState.UPLOADING:
        return not report.active and (
            job.start_requested_at is None or job.last_run_before_start is not None
        )
    return age.another or (
        age is RunAge.LOOKS_PREVIOUS
        and (job.state is PrintJobState.UPLOADING or not report.active)
    )


def _may_belong_to_unanswered_start(job: PrintJob, report: RunReport) -> bool:
    """Whether the run could be the one ``job`` started without hearing back.

    While the answer is pending nothing is recorded elsewhere, because the
    answer settles it. Once it is lost, the first run the printer names is the
    start's own, and every other one is another print. Before that, only a run
    that is over and older than the start certainly is. A start with a verified spool keeps
    its stricter rule: without the printer's own evidence the run stays separate,
    so that no unproven print can draw filament from that spool.
    """
    if (
        job.start_requested_at is None
        or job.remote_filename != report.filename
        or job.dedupe_absorbed_at is not None
        or report.identity
        or (_requires_moonraker_admission(job) and job.last_run_before_start is None)
    ):
        return False
    if job.state is PrintJobState.UPLOADING:
        return True
    if job.provider_job_id is not None or job.provider_started_at is not None:
        return not report.run.contradicts(job)
    age = report.age_for(job)
    return not age.another and (report.active or age is not RunAge.LOOKS_PREVIOUS)


def _awaiting_moonraker_identity(
    job: PrintJob, report: RunReport, has_start_intent: StartIntent
) -> bool:
    """Let a split status/history announcement attach before recording an external run."""
    reported, now = report.run, report.observed_at
    return (
        _requires_moonraker_admission(job)
        and (job.provider_job_id is None or job.provider_started_at is None)
        and (reported.run_id is None or reported.started_at is None)
        and dispatch_leases.fresh_start_request(job, now)
        and (reported.started_at is None or proves_own_run(job, reported, before=now))
        and (
            (
                job.state in (PrintJobState.STARTED, *OBSERVED_ACTIVE_JOB_STATES)
                and job.start_confirmed_at is not None
            )
            or (job.state is PrintJobState.UPLOADING and has_start_intent(job))
        )
    )


def _can_resume_moonraker_job(job: PrintJob, report: RunReport) -> bool:
    """Recover previously observed activity without proving a fresh start."""
    reported, now = report.run, report.observed_at
    requested = job.start_requested_at
    confirmed = job.start_confirmed_at
    return (
        _requires_moonraker_admission(job)
        and job.state in OBSERVED_ACTIVE_JOB_STATES
        and job.provider_job_id is None
        and job.provider_started_at is None
        and requested is not None
        and confirmed is not None
        and ensure_utc(requested) <= ensure_utc(confirmed) <= ensure_utc(now)
        and (reported.started_at is None or proves_own_run(job, reported, before=now))
    )


def may_show_the_run_before(job: PrintJob, report: RunReport) -> bool:
    """Whether a result under ``job``'s name can be how the print before it ended.

    A Bambu printer names the next print minutes before it begins it. Seen from
    the start of a connection, that looks like a print which ran and ended while
    nobody was listening. It matters only for a sent job never seen printing.
    """
    return (
        report.bambu
        and report.first_seen_over
        and not report.active
        and job.state in (PrintJobState.UPLOADING, PrintJobState.STARTED)
        and job.start_requested_at is not None
    )


def too_soon_to_end(job: PrintJob, report: RunReport, estimated_s: int | None) -> bool:
    """Whether ``job`` was sent too recently for this result to be its own.

    A completed print took its time. Half the slicer's estimate leaves room for
    the fastest speed profile, which is 1.66 times the normal one. A failure can
    come at any moment, so it waits only while the printer may still show the
    print before, and only when that one did not end well.
    """
    assert job.start_requested_at is not None
    since = ensure_utc(report.observed_at) - ensure_utc(job.start_requested_at)
    if report.state == "complete":
        return since < max(
            NEXT_RUN_NAMED_FOR, timedelta(seconds=(estimated_s or 0) / 2)
        )
    before = last_run_before(job)
    return since < NEXT_RUN_NAMED_FOR and (
        before is None or before.state not in ("complete", *_RESTING_STATES)
    )


def bambu_identity_matches(incoming: dict[str, str], candidate: dict[str, str]) -> bool:
    """Match only same-typed identities and reject conflicting fields."""

    shared_fields = incoming.keys() & candidate.keys()
    return bool(shared_fields) and all(
        incoming[field] == candidate[field] for field in shared_fields
    )


def _identityless_filename_match_allowed(
    bambu_printer: bool, candidate: PrintJob | ProductionAttempt
) -> bool:
    """Allow filename fallback without overriding an external Bambu identity.

    Callers use this only when the incoming report has no usable typed IDs.
    External rows with missing or zero IDs have the same filename-only evidence
    as provider-neutral reports; typed external rows still require identity.
    """
    if not bambu_printer:
        return True
    if candidate.state == PrintJobState.UPLOADING:
        return False
    return candidate.source == "vault" or not bambu_identity(candidate)


def _bambu_project_task_transition(report: RunReport, candidate: PrintJob) -> bool:
    """Allow only an active project-only to task-only filename hand-off."""

    candidate_identity = bambu_identity(candidate)
    if (
        candidate.source != "external"
        or candidate.remote_filename != report.filename
        or candidate.finished_at is not None
        or candidate.started_at is None
        or candidate.state not in OBSERVED_ACTIVE_JOB_STATES
        or not report.active
        or set(candidate_identity) != {"external_project_id"}
        or set(report.identity) != {"external_task_id"}
    ):
        return False
    return (
        candidate_identity["external_project_id"] != report.identity["external_task_id"]
    )


def still_matches(
    job: PrintJob, report: RunReport, has_start_intent: StartIntent
) -> bool:
    """Whether the job matched to this printer's previous report is still the one."""
    if (
        job.dedupe_absorbed_at is not None
        or job.printer_id != report.printer_id
        or job.finished_at is not None
        or job.state is PrintJobState.QUEUED
        or job.hold_reason is not None
        or _belongs_to_older_run(job, report)
        or not _admits(job, report, has_start_intent)
    ):
        return False
    if report.identity:
        return bambu_identity_matches(
            report.identity, bambu_identity(job)
        ) or _bambu_project_task_transition(report, job)
    return (
        job.remote_filename == report.filename
        and _identityless_filename_match_allowed(report.bambu, job)
        and not report.run.contradicts(job)
    )


def recorded_under_former_name(
    report: RunReport,
    short_filename: str | None,
    jobs: RecordedJobs,
    *,
    first_report: bool,
) -> PrintJob | None:
    """The job of this run from when PrintStash named its file in another way.

    PrusaLink jobs had the 8.3 name without a folder, which one file of the top
    folder has. OctoPrint jobs had no folder. Files in several folders can share that
    name, so only the printer's latest job is taken, on the first report of a process.
    """
    if any(job.remote_filename == report.filename for job in jobs.unfinished):
        return None
    folder, _, name = report.filename.rpartition("/")
    if report.provider is PrinterProvider.PRUSALINK:
        return next(
            (
                job
                for job in jobs.unfinished
                if job.remote_filename == short_filename
                and not report.run.contradicts(job)
                and (not folder or report.run.names(job))
            ),
            None,
        )
    if report.provider is not PrinterProvider.OCTOPRINT or not folder:
        return None
    latest = next(jobs.newest(true()), None) if first_report else None
    if (
        latest is None
        or latest.source != "external"
        or latest.remote_filename != name
        or (latest.finished_at is None) is not report.active
    ):
        return None
    return latest


def match_typed_identity(report: RunReport, jobs: RecordedJobs) -> PrintJob | None:
    """The job carrying this report's Bambu identity, or the project sent with it."""
    if report.identity:
        carries_identity = or_(
            *(
                col(getattr(PrintJob, field)) == value
                for field, value in report.identity.items()
            )
        )
        for candidate in jobs.newest(carries_identity):
            if bambu_identity_matches(report.identity, bambu_identity(candidate)):
                return candidate
    subtask = report.identity.get("external_subtask_id")
    if not report.bambu or not subtask:
        return None
    return next(
        (
            row
            for row in jobs.unfinished
            if row.source == "vault"
            and row.plate_index is not None
            and row.provider_job_id == subtask
            and row.finished_at is None
            and not bambu_identity(row)
            and row.state in _UNFINISHED_JOB_STATES
        ),
        None,
    )


def unknown_outcomes_named_by(
    report: RunReport, jobs: RecordedJobs, *, now: datetime
) -> Iterator[PrintJob]:
    """Recent dispatches with an unknown outcome that this report proves started."""
    subtask = report.identity.get("external_subtask_id")
    if (
        not report.bambu
        or not subtask
        or report.state not in (*_ACTIVE_REPORT_STATES, "complete")
    ):
        return
    for row in jobs.every(col(PrintJob.provider_job_id) == subtask):
        if (
            row.provider_job_id == subtask
            and row.state == PrintJobState.FAILED
            and row.error == dispatch_leases.OUTCOME_UNKNOWN
            and timedelta(0)
            <= ensure_utc(now) - ensure_utc(row.dispatch_claimed_at or row.created_at)
            <= dispatch_leases.DISPATCH_LEASE_MAX_AGE
        ):
            yield row


def _recent_plain_start(
    report: RunReport, jobs: RecordedJobs, now: datetime
) -> PrintJob | None:
    """The one acknowledged plain G-code start at the exact reported cache path."""
    if not report.bambu or not report.identity or not report.active:
        return None
    starting = [
        row
        for row in jobs.unfinished
        if row.source == "vault"
        and row.plate_index is None
        and row.state == PrintJobState.STARTED
        and row.started_at is not None
        and row.finished_at is None
        and not bambu_identity(row)
        and row.provider_job_id is None
        and report.cache_path == f"/cache/{row.remote_filename}"
        and timedelta(0)
        <= ensure_utc(now) - ensure_utc(row.started_at)
        <= timedelta(seconds=60)
    ]
    return starting[0] if len(starting) == 1 else None


def match_named_run(
    report: RunReport,
    rows: Sequence[PrintJob],
    has_start_intent: StartIntent,
    *,
    unanswered: PrintJob | None,
) -> PrintJob | None:
    """The job that already carries the reported run ID."""
    run = report.run
    if run.run_id is None:
        return None
    return next(
        (
            candidate
            for candidate in rows
            if candidate is not unanswered
            and (
                candidate.remote_filename == report.filename
                or (
                    run.started_at is not None
                    and candidate.provider_started_at is not None
                )
            )
            and candidate.dedupe_absorbed_at is None
            and run.names(candidate)
            and not run.contradicts(candidate)
            and _admits(candidate, report, has_start_intent)
        ),
        None,
    )


def _unfinished_with_filename(
    report: RunReport, jobs: RecordedJobs, has_start_intent: StartIntent
) -> list[PrintJob]:
    if report.identity:
        return []
    return [
        candidate
        for candidate in jobs.unfinished
        if candidate.remote_filename == report.filename
        and candidate.finished_at is None
        and candidate.dedupe_absorbed_at is None
        and candidate.state in _UNFINISHED_JOB_STATES
        and _identityless_filename_match_allowed(report.bambu, candidate)
        and not report.run.contradicts(candidate)
        and _admits(candidate, report, has_start_intent)
    ]


def _choose_by_filename(
    report: RunReport, candidates: Sequence[PrintJob]
) -> PrintJob | None:
    """Take the newest candidate, except on Moonraker, where it must stand alone."""
    if not report.moonraker:
        return next(iter(candidates), None)
    active_candidates = [
        candidate
        for candidate in candidates
        if candidate.state in OBSERVED_ACTIVE_JOB_STATES
    ]
    exact_terminal_commands = [
        candidate
        for candidate in candidates
        if report.state in TERMINAL_REPORT_STATES
        and _requires_moonraker_admission(candidate)
        and candidate.provider_job_id is None
        and candidate.provider_started_at is None
    ]
    matching = exact_terminal_commands or active_candidates or candidates
    return matching[0] if len(matching) == 1 else None


def starts_after_unnamed_cancellation(job: PrintJob, report: RunReport) -> bool:
    return (
        report.moonraker
        and job.state is PrintJobState.CANCELLED
        and job.provider_job_id is None
        and job.provider_started_at is None
        and job.finished_at is not None
        and report.run.started_at is not None
        and ensure_utc(report.run.started_at) > ensure_utc(job.finished_at)
    )


def cancelled_unnamed(job: PrintJob) -> bool:
    """Whether an operator closed the job before its printer named the run."""
    return (
        job.state is PrintJobState.CANCELLED
        and job.start_requested_at is not None
        and job.provider_job_id is None
        and job.provider_started_at is None
    )


def _begins_after_cancellation(job: PrintJob, report: RunReport) -> bool:
    """Whether the elapsed time of a running print shows it began after the cancel."""
    return (
        report.active
        and report.began_by is not None
        and job.finished_at is not None
        and report.began_by - ensure_utc(job.finished_at) > _REPORT_DELAY
    )


def confirms_cancelled_start(job: PrintJob, report: RunReport) -> bool:
    """Moonraker can name a watched start after the operator has cancelled it."""
    return (
        report.moonraker
        and not report.pending_invalidated
        and job.state is PrintJobState.CANCELLED
        and job.started_at is not None
        and job.finished_at is not None
        and report.pending_start == (job.id, job.start_requested_at)
        and report.filename == job.remote_filename
        and report.run.run_id is not None
        and report.run.started_at is not None
        and not starts_after_unnamed_cancellation(job, report)
        and not report.run.contradicts(job)
        and confirmed_start_owns_run(job, report.run)
    )


def _match_pending_start(
    report: RunReport, jobs: RecordedJobs, pending: PendingStart
) -> PrintJob | NoMatch | None:
    """Keep following the command this connection provisionally matched."""
    for candidate in jobs.every(col(PrintJob.id) == pending[0]):
        if (candidate.id, candidate.start_requested_at) != pending:
            continue
        if (
            candidate.remote_filename != report.filename
            or candidate.provider_job_id is not None
            or candidate.provider_started_at is not None
            or candidate.dedupe_absorbed_at is not None
        ):
            return None
        if candidate.finished_at is not None:
            if (
                candidate.state is not PrintJobState.CANCELLED
                or candidate.started_at is None
            ):
                return None
            if (
                report.pending_invalidated
                or starts_after_unnamed_cancellation(candidate, report)
                or _begins_after_cancellation(candidate, report)
            ):
                return NoMatch.UNRECORDED
            if report.run.run_id is None or report.run.started_at is None:
                if not report.active:
                    return None
                since_cancel = report.observed_at - ensure_utc(candidate.finished_at)
                return (
                    NoMatch.AMBIGUOUS
                    if since_cancel < _CANCEL_CARRIED_OUT_WITHIN
                    else NoMatch.UNRECORDED
                )
            return (
                candidate
                if confirms_cancelled_start(candidate, report)
                else NoMatch.UNRECORDED
            )
        if candidate.state in _UNFINISHED_JOB_STATES and (
            report.run.started_at is None
            or proves_own_run(candidate, report.run, before=report.observed_at)
        ):
            return candidate
    return None


def _match_awaited_start(
    report: RunReport,
    jobs: RecordedJobs,
    has_start_intent: StartIntent,
    *,
    resumable: bool,
) -> Matched | NoMatch:
    """Tie an unidentified run to the only command that could have started it."""
    awaiting = [
        candidate
        for candidate in jobs.unfinished
        if candidate.remote_filename == report.filename
        and candidate.finished_at is None
        and candidate.dedupe_absorbed_at is None
        and (
            _awaiting_moonraker_identity(candidate, report, has_start_intent)
            or (resumable and _can_resume_moonraker_job(candidate, report))
        )
    ]
    if not awaiting:
        return NoMatch.UNRECORDED
    if len(awaiting) > 1:
        return NoMatch.AMBIGUOUS
    [job] = awaiting
    assert job.id is not None
    assert job.start_requested_at is not None
    return Matched(job, (job.id, job.start_requested_at))


def _cancelled_before_its_first_report(
    report: RunReport, jobs: RecordedJobs
) -> PendingStart | None:
    """The start an operator cancelled before the printer had reported it.

    Its first report was already on the way and arrives just after the cancel.
    The run's identity, once reported, tells it from a later print of the file. A
    printer that came to rest after the cancel is on a later print already.
    """
    now = report.observed_at
    job = next(
        jobs.newest(
            and_(
                col(PrintJob.remote_filename) == report.filename,
                col(PrintJob.finished_at) > now - _LATE_STATUS_WITHIN,
            )
        ),
        None,
    )
    if (
        job is None
        or job.id is None
        or job.state is not PrintJobState.CANCELLED
        or job.start_requested_at is None
        or job.started_at is None
        or job.provider_job_id is not None
        or job.provider_started_at is not None
        or job.dedupe_absorbed_at is not None
    ):
        return None
    assert job.finished_at is not None
    if report.rested_at is not None and report.rested_at > ensure_utc(job.finished_at):
        return None
    if _begins_after_cancellation(job, report):
        return None
    if report.run.started_at is not None and (
        starts_after_unnamed_cancellation(job, report)
        or not proves_own_run(job, report.run, before=now)
    ):
        return None
    return job.id, job.start_requested_at


def _match_provisionally(
    report: RunReport,
    jobs: RecordedJobs,
    has_start_intent: StartIntent,
    *,
    resumable: bool,
) -> MatchDecision | None:
    if not report.moonraker:
        return None
    decision: Matched | NoMatch = NoMatch.UNRECORDED
    if report.pending_start is not None:
        job = _match_pending_start(report, jobs, report.pending_start)
        if isinstance(job, NoMatch):
            return job
        if job is not None:
            decision = Matched(job, report.pending_start)
    elif report.active:
        decision = _match_awaited_start(
            report, jobs, has_start_intent, resumable=resumable
        )
        if decision is NoMatch.UNRECORDED:
            cancelled = _cancelled_before_its_first_report(report, jobs)
            if cancelled is not None:
                return StartUnproven(cancelled)
    if (
        isinstance(decision, Matched)
        and decision.pending_start is not None
        and decision.job.state is PrintJobState.UPLOADING
        and not (
            report.pending_terminal
            and report.run.run_id is not None
            and report.run.started_at is not None
            and has_start_intent(decision.job)
        )
    ):
        return StartUnproven(decision.pending_start)
    return None if decision is NoMatch.UNRECORDED else decision


def _latest_finished(report: RunReport, jobs: RecordedJobs) -> PrintJob | None:
    """The finished job a repeated terminal report is still talking about.

    A history import can record an older run after the job was created, so runs
    known to come before the job do not stand between it and the report.
    """
    if report.identity or report.state not in TERMINAL_REPORT_STATES:
        return None
    finished = and_(
        col(PrintJob.remote_filename) == report.filename,
        col(PrintJob.finished_at).is_not(None),
    )
    latest = next(
        (
            candidate
            for candidate in jobs.newest(
                and_(finished, report.run.uncontradicted_jobs())
            )
            if _may_repeat_finished(candidate, report)
            and not report.run.contradicts(candidate)
        ),
        None,
    )
    if latest is None or _follows_finished_job(report, latest):
        return None
    recorded_later = takewhile(
        lambda candidate: candidate is not latest,
        jobs.newest(and_(finished, col(PrintJob.created_at) >= latest.created_at)),
    )
    if all(
        _ran_before(other, latest)
        for other in recorded_later
        if _may_repeat_finished(other, report)
    ):
        return latest
    return None


def _may_repeat_finished(job: PrintJob, report: RunReport) -> bool:
    return (
        job.remote_filename == report.filename
        and job.finished_at is not None
        and job.dedupe_absorbed_at is None
        and _identityless_filename_match_allowed(report.bambu, job)
    )


def _ran_before(other: PrintJob, job: PrintJob) -> bool:
    age = recorded_run_age(
        job, ReportedRun(other.provider_job_id, other.provider_started_at)
    )
    return age is RunAge.PREVIOUS or (
        age is RunAge.UNKNOWN
        and other.finished_at is not None
        and job.start_requested_at is not None
        and ensure_utc(other.finished_at) <= ensure_utc(job.start_requested_at)
    )


def _follows_finished_job(report: RunReport, job: PrintJob) -> bool:
    """Whether the run is another print than the one ``job`` finished with.

    It matters only for a job that never learned its run: one an operator
    closed, or one whose start was refused.
    """
    if job.provider_job_id is not None or job.provider_started_at is not None:
        return False
    if starts_after_unnamed_cancellation(job, report):
        return True
    age = report.age_for(job)
    never_ran = (
        job.state is PrintJobState.FAILED
        and job.started_at is None
        and job.error != dispatch_leases.OUTCOME_UNKNOWN
    )
    if age.another or (age is RunAge.NEW and never_ran):
        return True
    return (
        age is not RunAge.NEW
        and report.run.started_at is not None
        and job.finished_at is not None
        and ensure_utc(report.run.started_at) - ensure_utc(job.finished_at)
        > CLOCK_TOLERANCE
    )


def match_run(
    report: RunReport,
    jobs: RecordedJobs,
    has_start_intent: StartIntent,
    *,
    now: datetime,
    unanswered: PrintJob | None,
) -> MatchDecision:
    """Match a report no typed identity or run ID settled.

    ``unanswered`` is the job that keeps the printer reserved because the
    outcome of its start is unknown.
    """
    job = next(
        (row for row in jobs.unfinished if _bambu_project_task_transition(report, row)),
        None,
    )
    if job is None:
        job = _recent_plain_start(report, jobs, now)
    if job is not None:
        return Matched(job)
    candidates = [
        row
        for row in _unfinished_with_filename(report, jobs, has_start_intent)
        if not _belongs_to_older_run(row, report)
    ]
    job = _choose_by_filename(report, candidates)
    if job is not None:
        return Matched(job)
    waiting = [
        row
        for row in newest_first(
            [
                *(r for r in jobs.unfinished if r.state is PrintJobState.UPLOADING),
                *([unanswered] if unanswered is not None else []),
            ]
        )
        if _may_belong_to_unanswered_start(row, report)
    ]
    plain = [row for row in waiting if not _requires_moonraker_admission(row)]
    if plain:
        return Unanswered(plain[0])
    provisional = _match_provisionally(
        report,
        jobs,
        has_start_intent,
        resumable=report.resume_active and not candidates,
    )
    if provisional is not None:
        return provisional
    if waiting:
        return Unanswered(waiting[0])
    latest = _latest_finished(report, jobs)
    return NoMatch.UNRECORDED if latest is None else Matched(latest)


def repeats_finished_run(job: PrintJob, report: RunReport) -> bool:
    """Whether a report matched to a finished job only repeats that job's outcome.

    A printer can go on printing for a while after PrintStash cancelled its run.
    Some printers count their runs from the beginning again, so later the same
    number is another print. A status of a Centauri Carbon from before the end can
    arrive shortly after it. Later, the print whose job was closed goes on.
    """
    return (
        not report.active
        or (
            report.provider is PrinterProvider.ELEGOO_CENTAURI
            and report.run.names(job)
            and job.error != PROVIDER_JOB_DISAPPEARED
            and job.finished_at is not None
            and ensure_utc(report.observed_at) - ensure_utc(job.finished_at)
            < _LATE_STATUS_WITHIN
        )
        or confirms_cancelled_start(job, report)
        or (
            job.state is PrintJobState.CANCELLED
            and job.finished_at is not None
            and report.run.names(job)
            and ensure_utc(report.observed_at) - ensure_utc(job.finished_at)
            < _CANCEL_CARRIED_OUT_WITHIN
        )
        or (
            report.run.started_at is not None
            and job.provider_started_at is not None
            and not report.run.contradicts(job)
        )
    )


def ends_cancelled_run(job: PrintJob, report: RunReport, *, watched: bool) -> bool:
    """Whether a report says how the run of a job that was cancelled ended.

    PrintStash closes a job when it sends the cancel, so what the print used
    arrives later. Only the job's own run may supply it: one that carries the
    same identity, or, from a printer that gives none, the run this connection
    was watching. A filename alone could be another print of the same file.
    """
    if (
        job.state is not PrintJobState.CANCELLED
        or job.started_at is None
        or report.active
        or report.run.contradicts(job)
    ):
        return False
    return (
        watched
        or report.run.names(job)
        or (report.run.started_at is not None and job.provider_started_at is not None)
        or bambu_identity_matches(report.identity, bambu_identity(job))
    )


def repeats_run_outside_history(attempt: ProductionAttempt, report: RunReport) -> bool:
    """Whether an outcome only repeats a finished run whose job left the history.

    ``attempt`` is the printer's last finished run. A reported run that
    contradicts it is another print. Otherwise a typed identity decides, and
    without one the filename does, except that a finished print never repeats
    one that was cancelled or failed.
    """
    if report.state not in TERMINAL_REPORT_STATES:
        return False
    if report.run.contradicts(attempt):
        return False
    if report.identity:
        return bambu_identity_matches(report.identity, bambu_identity(attempt))
    if report.state == "complete" and attempt.state is not PrintJobState.COMPLETED:
        return False
    return (
        attempt.remote_filename == report.filename
        and _identityless_filename_match_allowed(report.bambu, attempt)
    )
