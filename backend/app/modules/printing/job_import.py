"""Import finished print runs from a printer's own history.

Kept separate from ``print_results`` (which owns post-completion side effects
for jobs already tracked in the vault). This module owns turning the runs a
printer reports (:class:`printstash_core.printers.ProviderRun`, from any
provider with ``Capability.PRINT_HISTORY``) into one ``PrintJob`` per run: a
new row, or an attempt PrintStash already recorded, completed with what the
printer measured.

Two scopes share one rule set. A Model import (the per-Model endpoint) takes
only runs of that Model's G-code files. A printer import (the history sync
Job) takes every run: a run whose file is one Library G-code file is
attributed to it, and any other run is an unattributed attempt, like a print
live tracking saw start outside PrintStash.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Hashable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import batched

from printstash_core.printers import (
    Capability,
    HistoryCursor,
    PrintHistoryClient,
    ProviderCapabilities,
    ProviderRun,
    RunOutcome,
)
from printstash_core.printers.history import SliceFacts
from sqlalchemy import NotNullable, func, or_
from sqlalchemy import select as sa_select
from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    SENTINEL_MODEL_HASH,
    File,
    FileType,
    Metadata,
    Model,
    OperatorGateState,
    Printer,
    PrinterHistorySync,
    PrinterProvider,
    PrintJob,
    PrintJobState,
)
from app.db.models.production_attempts import (
    ProductionAttempt,
    ProductionAttemptSource,
)
from app.db.models.types import MONITORING_PROVIDERS, PROVIDER_JOB_DISAPPEARED
from app.db.scopes import live
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.administration.audit import insert_audited_rows
from app.modules.administration.runtime_config import auto_mark_known_good_enabled
from app.modules.analytics.jobs import nudge_projection
from app.modules.printing import (
    attempt_shares,
    direct_prints,
    dispatch_leases,
    failure_categories,
    print_results,
    print_spools,
    production_attempts,
    production_costing,
    revision_names,
    spool_consumption,
    spool_receipts,
)
from app.modules.printing import filament as filament_svc
from app.modules.printing.attempt_shares import Counter
from app.modules.printing.costing import cost_profiles
from app.modules.printing.job_lifecycle import PRINT_JOB
from app.modules.printing.print_spools import ReportedSpool, SpoolSnapshot
from app.modules.printing.printer_reports import (
    CLOCK_TOLERANCE,
    ReportedRun,
    epoch_instant,
)
from app.modules.printing.revision_names import LibraryRevision
from app.modules.printing.start_evidence import (
    CLOCK_ERROR_LIMIT,
    RunAge,
    last_run_before,
    proves_own_run,
    recorded_run_age,
    runs_since,
)
from app.modules.printing.unattributed import ensure_unattributed_artifact
from app.schemas.models import ImportedPrintJobRead

_STATES = {
    RunOutcome.COMPLETED: PrintJobState.COMPLETED,
    RunOutcome.CANCELLED: PrintJobState.CANCELLED,
    RunOutcome.FAILED: PrintJobState.FAILED,
}
# Live tracking closes an attempt whose print vanished from the printer's
# status as failed with this error; the printer's history knows better.
_DISAPPEARED = PROVIDER_JOB_DISAPPEARED
_OPERATIONAL_FAILURES = frozenset(
    {
        _DISAPPEARED,
        dispatch_leases.OUTCOME_UNKNOWN,
        "operator_confirmed_not_printed",
        "operator_marked_failed",
    }
)

# Two records of the printer's own start time for one run must agree.
_SAME_INSTANT = timedelta(seconds=1)
# A provider's run ID matches a recorded attempt only when the start the
# attempt recorded, if any, agrees: Moonraker reuses IDs after deletions.
_ID_START_TOLERANCE = timedelta(seconds=2)
_LOST_START_WINDOW = dispatch_leases.START_OBSERVATION_MAX_AGE + CLOCK_TOLERANCE


@dataclass(frozen=True, slots=True)
class _PrintedFile:
    """What a printer says of a file: its name, and more when it knows it."""

    name: str
    size: int | None
    sliced: SliceFacts

    @classmethod
    def of(cls, run: ProviderRun) -> _PrintedFile:
        return cls(run.filename, run.file_size, run.sliced)


def _reported_spools(run: ProviderRun) -> tuple[ReportedSpool, ...]:
    """History supplies provider-scoped IDs without inventory identity."""
    return tuple(
        ReportedSpool(entry.provider, SpoolSnapshot(spool_id, None, None))
        for entry in run.spools
        for spool_id in entry.spool_ids
    )


def _naive(moment: datetime) -> datetime:
    return ensure_utc(moment).replace(tzinfo=None)


@dataclass(frozen=True)
class _Run:
    """One finished run in this import, with the attempt it would become."""

    index: int
    run: ProviderRun
    name: str
    # The Library revision it is attributed to; None for an unattributed run.
    revision: LibraryRevision | None
    state: PrintJobState
    started_at: datetime
    began_at: datetime
    finished_at: datetime | None

    @property
    def file_id(self) -> int | None:
        return self.revision.file_id if self.revision is not None else None

    @property
    def model_id(self) -> int | None:
        return self.revision.model_id if self.revision is not None else None

    def logged_as(self, remote_filename: str) -> bool:
        """Whether a manual log of this run would carry this filename.

        A person logs the stored revision, whose name can differ from the
        printer's: it may be in a folder there or extracted from its archive.
        """
        name = remote_filename.lower()
        return name == self.name or (
            self.revision is not None and name == self.revision.filename.lower()
        )

    @property
    def midpoint(self) -> datetime:
        end = self.finished_at or self.began_at
        return self.began_at + (end - self.began_at) / 2


@dataclass(frozen=True)
class RunImport:
    """What one reported run did to the printer's attempts.

    ``imported`` is a run that became an attempt on its Library revision: a
    new row, or an unattributed live capture of it now attached to the
    revision. ``updated`` is a recorded attempt that gained facts from the
    run (its outcome, duration, filament, energy, or run identity).
    ``holds_bed_as`` is the job that keeps the bed from now on because of it.
    """

    run: ProviderRun
    file_id: int | None
    imported: bool
    updated: bool = False
    holds_bed_as: int | None = None

    def as_read(self) -> ImportedPrintJobRead:
        run = self.run
        return ImportedPrintJobRead(
            filename=run.filename,
            status=run.status,
            print_duration=run.print_duration_s,
            start_time=run.started_at.timestamp(),
            end_time=run.finished_at.timestamp() if run.finished_at else None,
            matched_file_id=self.file_id,
            imported=self.imported,
        )


def _ids_disagree(run: ProviderRun, job: PrintJob | ProductionAttempt) -> bool:
    return (
        run.run_id is not None
        and job.provider_job_id is not None
        and job.provider_job_id != run.run_id
    )


def _id_match(run: _Run, job: PrintJob | ProductionAttempt) -> bool:
    """Whether ``job`` recorded this run under the provider's run ID."""
    if run.run.run_id is None or job.provider_job_id != run.run.run_id:
        return False
    return (
        job.provider_started_at is None
        or abs(job.provider_started_at - run.started_at) <= _ID_START_TOLERANCE
    )


def _can_own_unseen_run(job: PrintJob) -> bool:
    """Whether a start still lacks its run: it is open, lost, or closed as printed."""
    return (
        job.finished_at is None
        or job.state is PrintJobState.COMPLETED
        or job.error in (_DISAPPEARED, dispatch_leases.OUTCOME_UNKNOWN)
    )


def _distance_from_last_run(run: _Run, job: PrintJob) -> float:
    """How far behind the run before ``job`` this one is, by the printer's count.

    Without a count, by how long after it began, on one clock.
    """
    before = last_run_before(job)
    if before is not None and (runs := runs_since(before, run.run.run_id)):
        return float(runs)
    began = epoch_instant(before.started_at) if before is not None else None
    return (run.started_at - (began or datetime.min)).total_seconds()


def _distance_from_command(run: _Run, job: PrintJob) -> float | None:
    """Match a start nobody saw printing to a run that spans the time after it.

    It compares two clocks, so it holds only while they differ by less than half
    the print. A job closed as printed also bounds the run from above.
    """
    requested = job.start_requested_at
    if requested is None or job.started_at is not None:
        return None
    closed = job.finished_at if job.state is PrintJobState.COMPLETED else None
    if run.midpoint < requested - CLOCK_TOLERANCE or (
        closed is not None and run.midpoint > closed + CLOCK_TOLERANCE
    ):
        return None
    return abs((requested - run.began_at).total_seconds())


def _ended_before(run: _Run, start: datetime) -> bool:
    return run.finished_at is not None and run.finished_at < start


def _distance_from_start(run: _Run, job: PrintJob) -> float | None:
    """Match a run to the start that produced it, by the printer's own evidence.

    An answer that is still pending is not guessed: without that evidence only
    clocks are left, and closing the job by them would free a printer that may
    be printing. Once the answer is lost, they must agree within a minute, and a
    run that ended before the command is never its result.
    """
    age = recorded_run_age(job, ReportedRun(run.run.run_id, run.started_at))
    if age.another or not _can_own_unseen_run(job):
        return None
    if age is RunAge.NEW:
        return _distance_from_last_run(run, job)
    requested = job.start_requested_at
    if requested is None or job.state is PrintJobState.UPLOADING:
        return None
    if job.error == dispatch_leases.OUTCOME_UNKNOWN:
        if _ended_before(run, requested):
            return None
        distance = abs(requested - run.began_at)
        return distance.total_seconds() if distance <= _LOST_START_WINDOW else None
    return _distance_from_command(run, job)


def _measured_match(
    run: _Run, job: PrintJob | ProductionAttempt, provider: PrinterProvider
) -> float | None:
    """Distance between a run and an attempt PrintStash timed, if they match.

    A printer runs one job at a time, so a run PrintStash measured live, on its
    own clock, is the recorded attempt whose time span contains the run's
    midpoint. Whether Creality writes the same second in its status and in its
    history is not known, and no run ID links the two.
    """
    if _ids_disagree(run.run, job):
        return None
    if job.provider_started_at is not None:
        distance = abs(job.provider_started_at - run.started_at)
        same_start = (
            CLOCK_TOLERANCE
            if provider is PrinterProvider.CREALITY_LAN
            else _SAME_INSTANT
        )
        return distance.total_seconds() if distance <= same_start else None
    if job.source == "printer_history":
        if job.started_at is None:
            return None
        distance = abs(job.started_at - run.started_at)
        return distance.total_seconds() if distance <= _SAME_INSTANT else None
    if isinstance(job, PrintJob):
        if (distance := _distance_from_start(run, job)) is not None:
            return distance
        if job.state is PrintJobState.UPLOADING or (
            recorded_run_age(job, ReportedRun(run.run.run_id, run.started_at)).another
        ):
            return None
    if isinstance(job, PrintJob) and job.error == dispatch_leases.OUTCOME_UNKNOWN:
        # A dispatch timestamp can correlate a run in history, but is never
        # itself recorded as the physical start. The provider supplies that.
        dispatched = _naive(job.dispatch_claimed_at or job.created_at)
        if _ended_before(run, _naive(job.start_requested_at or dispatched)):
            return None
        distance = abs(dispatched - run.began_at)
        return distance.total_seconds() if distance <= CLOCK_TOLERANCE else None
    if (
        isinstance(job, PrintJob)
        and job.source == "vault"
        and job.state in production_attempts.TERMINAL
        and job.started_at is None
        and job.error != _DISAPPEARED
    ):
        return None
    start = job.started_at
    if start is None:
        if job.finished_at is None or run.finished_at is None:
            return None
        distance = abs(job.finished_at - run.finished_at)
        return distance.total_seconds() if distance <= CLOCK_TOLERANCE else None
    end = job.finished_at
    if end is None and job.state in production_attempts.TERMINAL:
        end = start
    # An attempt still open has no end yet: the printer finished it unseen.
    if start - CLOCK_TOLERANCE <= run.midpoint and (
        end is None or run.midpoint <= end + CLOCK_TOLERANCE
    ):
        return abs((start - run.began_at).total_seconds())
    return None


def _history_can_finish(job: PrintJob) -> bool:
    return (job.state in production_attempts.ACTIVE and job.finished_at is None) or (
        job.state is PrintJobState.FAILED and job.error == _DISAPPEARED
    )


def watched_ultimaker_ids(session: Session, printer_id: int) -> set[str]:
    """Unresolved UUIDs from live monitoring, including retained executions."""
    jobs = select(col(PrintJob.provider_job_id)).where(
        PrintJob.printer_id == printer_id,
        live(PrintJob),
        PrintJob.source == "external",
        col(PrintJob.provider_job_id).is_not(None),
        or_(
            col(PrintJob.state).in_(production_attempts.ACTIVE),
            col(PrintJob.error) == _DISAPPEARED,
        ),
    )
    attempts = select(col(ProductionAttempt.provider_job_id)).where(
        ProductionAttempt.printer_id == printer_id,
        ProductionAttempt.provider == PrinterProvider.ULTIMAKER,
        ProductionAttempt.source == ProductionAttemptSource.EXTERNAL,
        col(ProductionAttempt.provider_job_id).is_not(None),
        ProductionAttempt.error == _DISAPPEARED,
    )
    return {
        identifier
        for query in (jobs, attempts)
        for identifier in session.exec(query)
        if identifier is not None
    }


def _facts_about(run: _Run, recorded: PrintJob | ProductionAttempt | None) -> _Run:
    """What the run adds to its attempt.

    A record that was cut short measured only a part of a print that PrintStash
    saw end.
    """
    if (
        recorded is None
        or not run.run.cut_short
        or recorded.state not in production_attempts.TERMINAL
        or recorded.error in _OPERATIONAL_FAILURES
    ):
        return run
    return replace(run, run=run.run.without_end(), finished_at=None)


def _matches_observed_terminal(run: _Run, job: PrintJob) -> bool:
    if job.state is PrintJobState.FAILED and job.error in _OPERATIONAL_FAILURES:
        return False
    return (
        job.state in production_attempts.TERMINAL
        and job.state is run.state
        and job.started_at is not None
        and job.finished_at is not None
        and run.finished_at is not None
        and run.began_at <= job.finished_at
        and abs(run.finished_at - job.finished_at) <= CLOCK_TOLERANCE
    )


def _selected_dispatch_match(
    run: _Run, job: PrintJob, *, observed_at: datetime
) -> float | None:
    if job.state is PrintJobState.QUEUED or _ids_disagree(run.run, job):
        return None
    if job.provider_started_at is not None:
        if run.started_at != job.provider_started_at:
            return None
        if job.provider_job_id is not None:
            return -1.0 if run.run.run_id is not None else 0.0
    requested_at = job.start_requested_at
    if (
        requested_at is None
        or run.run.run_id is None
        or run.run.filename != job.remote_filename
    ):
        return None
    reported = ReportedRun(run.run.run_id, run.started_at)
    if recorded_run_age(job, reported) is RunAge.NEW and _can_own_unseen_run(job):
        return _distance_from_last_run(run, job)
    if (
        job.start_confirmed_at is None
        or job.state is PrintJobState.UPLOADING
        or not (_history_can_finish(job) or _matches_observed_terminal(run, job))
        or not proves_own_run(job, reported, before=observed_at)
    ):
        return None
    # History may arrive long after dispatch. Only the printer's start time
    # establishes whether this run belongs to the confirmed command window.
    return (run.started_at - requested_at).total_seconds()


def _recorded_names(filename: str, provider: PrinterProvider) -> set[str]:
    """The names an attempt of this file can have, in lower case.

    PrintStash used to record an OctoPrint file without its folder.
    """
    name = filename.lower()
    if provider is PrinterProvider.OCTOPRINT:
        return {name, revision_names.basename(name)}
    return {name}


def _pair_recorded_attempts(
    runs: list[_Run],
    recorded: list[PrintJob | ProductionAttempt],
    provider: PrinterProvider,
) -> dict[int, PrintJob | ProductionAttempt]:
    """Pair each run with at most one recorded attempt.

    Pairing is one-to-one so a single attempt never stands for several runs.
    An attempt that recorded the run's provider ID pairs first; measured
    attempts on any Model then pair by time, nearest start first. A manual
    log carries a user's account rather than a measurement: it stands for
    one remaining run of its own Model, the one nearest its time, or the
    oldest when it has none.
    """
    by_name: dict[str, list[PrintJob | ProductionAttempt]] = {}
    by_provider_id: dict[str, list[PrintJob | ProductionAttempt]] = {}
    for job in recorded:
        by_name.setdefault(job.remote_filename.lower(), []).append(job)
        if job.provider_job_id is not None and (
            provider is PrinterProvider.ULTIMAKER or job.provider_started_at is not None
        ):
            by_provider_id.setdefault(job.provider_job_id, []).append(job)

    selected_dispatches = {
        job.id
        for job in recorded
        if isinstance(job, PrintJob)
        and provider is PrinterProvider.MOONRAKER
        and job.source == "vault"
        and job.spool_selection_target is not None
    }
    observed_at = utcnow()
    candidates: list[tuple[float, int, PrintJob | ProductionAttempt]] = []
    for run in runs:
        # A printer-clock start plus the run ID identifies the execution even
        # if the provider reports a different path for the same file later.
        run_id = run.run.run_id
        if run_id is not None:
            for job in by_provider_id.get(run_id, ()):
                # Exact printer identity outranks a nearby recycled ID, even
                # after a path change. Spool reconciliation separately requires
                # the original filename. Never use clock tolerance for a
                # dispatch bound to a specific spool.
                if (
                    provider is PrinterProvider.ULTIMAKER
                    or job.provider_started_at == run.started_at
                ):
                    candidates.append((-3.0, run.index, job))
                elif isinstance(job, PrintJob) and job.id in selected_dispatches:
                    continue
                elif _id_match(run, job):
                    candidates.append((-2.0, run.index, job))
        named = [
            job
            for name in _recorded_names(run.name, provider)
            for job in by_name.get(name, ())
        ]
        if run.revision is not None:
            stored_name = run.revision.filename.lower()
            if stored_name != run.name:
                logged = by_name.get(stored_name, [])
                named = named + [job for job in logged if job.source == "manual"]
        for job in named:
            if isinstance(job, PrintJob) and job.source == "manual":
                continue
            if isinstance(job, PrintJob) and job.id in selected_dispatches:
                distance = _selected_dispatch_match(run, job, observed_at=observed_at)
                if distance is not None:
                    candidates.append((distance, run.index, job))
            elif job.provider_started_at is None and _id_match(run, job):
                candidates.append((-1.0, run.index, job))
            elif (distance := _measured_match(run, job, provider)) is not None:
                candidates.append((distance, run.index, job))
    pairs: dict[int, PrintJob | ProductionAttempt] = {}
    claimed: set[tuple[type, int | None]] = set()
    for _distance, index, job in sorted(candidates, key=lambda c: c[:2]):
        key = (type(job), job.id)
        if index not in pairs and key not in claimed:
            pairs[index] = job
            claimed.add(key)

    accounts = sorted(
        (
            job
            for job in recorded
            if isinstance(job, PrintJob)
            and (type(job), job.id) not in claimed
            and job.id not in selected_dispatches
            and job.state is not PrintJobState.UPLOADING
            and (
                job.source == "manual"
                or not (job.started_at or job.finished_at or job.dispatch_claimed_at)
            )
        ),
        key=lambda job: job.id or 0,
    )
    for job in accounts:
        when = job.started_at or job.finished_at
        remaining = [
            run
            for run in runs
            if run.index not in pairs
            and run.model_id == job.model_id
            and (
                run.logged_as(job.remote_filename)
                if job.source == "manual"
                else run.name == job.remote_filename.lower()
            )
        ]
        if not remaining:
            continue
        run = min(
            remaining,
            key=lambda run: (
                abs(run.began_at - when)
                if when is not None
                else run.began_at - datetime.min
            ),
        )
        pairs[run.index] = job
    return pairs


def _revisions_named(
    session: Session,
    remote_names: Collection[str],
    model_id: int | None,
    sentinel_model_id: int | None,
) -> dict[str, list[LibraryRevision]]:
    """G-code revisions by lower-case filename, oldest version first.

    This Model's files are all read, so any case compares in Python; SQLite's
    lower() folds ASCII only. Other Models' files are read by name.
    """
    wanted = {revision_names.basename(name) for name in remote_names}
    wanted.update(
        archive
        for name in remote_names
        if (archive := revision_names.sliced_archive_name(name)) is not None
    )
    base = sa_select(
        col(File.version),
        NotNullable(col(File.id)),
        col(File.model_id),
        col(File.original_filename),
        col(File.size_bytes),
        col(Metadata.estimated_time_s),
        col(Metadata.filament_length_mm),
    )
    base = base.outerjoin(Metadata, col(Metadata.file_id) == col(File.id)).where(
        live(File), col(File.file_type) == FileType.GCODE
    )
    if sentinel_model_id is not None:
        base = base.where(col(File.model_id) != sentinel_model_id)
    queries = [
        base.where(
            func.lower(File.original_filename).in_({name.lower() for name in batch})
            | col(File.original_filename).in_(batch)
        )
        for batch in batched(sorted(wanted), 250, strict=False)
    ]
    if model_id is not None:
        queries.append(base.where(col(File.model_id) == model_id))
    versions = {
        LibraryRevision(
            file_id, owner_id, filename, size, SliceFacts(seconds, filament_mm)
        ): version
        for query in queries
        for (
            version,
            file_id,
            owner_id,
            filename,
            size,
            seconds,
            filament_mm,
        ) in session.execute(query)
    }
    named: dict[str, list[LibraryRevision]] = {}
    for revision in sorted(versions, key=lambda row: (versions[row], row.file_id)):
        named.setdefault(revision.filename.lower(), []).append(revision)
    return named


def _revision_for(
    printed: _PrintedFile,
    named: dict[str, list[LibraryRevision]],
    model_id: int | None,
) -> LibraryRevision | None:
    """The revision a filename stands for, or None rather than a guess.

    A stored filename names the newest revision of the one Model that uses it,
    or of the Model being imported. Revisions with the size the printer reports come
    before the others, whichever Model has them. Without one, a revision with another
    print time and other filament is not the file, and the closest one is. Failing that, ``<stem>.gcode`` can come from
    the sliced archive ``<stem>.gcode.3mf``. That is weaker evidence, so no other
    Model may use the archive's name, and the whole Library only one revision.
    """
    exact = named.get(revision_names.basename(printed.name).lower(), [])
    if exact:
        same_size = [row for row in exact if row.size_bytes == printed.size]
        exact = same_size or exact
        if model_id is not None:
            exact = [revision for revision in exact if revision.model_id == model_id]
        if len({row.model_id for row in exact}) != 1:
            return None
        if same_size:
            return exact[-1]
        return revision_names.closest_slice(exact, printed.sliced)
    archive = revision_names.sliced_archive_name(printed.name)
    archives = named.get(archive.lower(), []) if archive is not None else []
    if model_id is None:
        return archives[0] if len(archives) == 1 else None
    return archives[-1] if {row.model_id for row in archives} == {model_id} else None


def _attributed_revisions(
    session: Session,
    printed: Collection[_PrintedFile],
    model_id: int | None,
    sentinel_model_id: int | None,
) -> dict[_PrintedFile, LibraryRevision]:
    """The Library revision of each file that a printer names and one can match."""
    remote_names = {file.name for file in printed}
    marked = revision_names.marked_revisions(session, remote_names)
    named = _revisions_named(session, remote_names, model_id, sentinel_model_id)
    found: dict[_PrintedFile, LibraryRevision] = {}
    for file in printed:
        proven = marked.get(file.name)
        if proven is None:
            revision = _revision_for(file, named, model_id)
        else:
            revision = proven if model_id in (None, proven.model_id) else None
        if revision is not None:
            found[file] = revision
    return found


def _grams(
    provider: PrinterProvider, used_mm: float | None, material: str | None
) -> float | None:
    """The weight of a reported length, unless the material is only assumed.

    Creality names no material with its length, live or in its history.
    """
    if used_mm is None or provider is PrinterProvider.CREALITY_LAN:
        return None
    return filament_svc.mm_to_grams(used_mm, material) if used_mm else 0.0


def _told_end(job: PrintJob, run: _Run) -> datetime | None:
    """The end the history tells for a print whose recorded end is late or unproven.

    A connection that comes back after the print learns of the end late. With a wall
    time, the length of the run is counted from the recorded start, so the hour the
    printer shows does not matter. Without one, its end counts only inside the print.
    """
    if (
        job.state is not run.state
        or run.run.cut_short
        or run.finished_at is None
        or job.started_at is None
        or job.finished_at is None
    ):
        return None
    began, recorded = ensure_utc(job.started_at), ensure_utc(job.finished_at)
    ended = ensure_utc(run.finished_at)
    if run.run.total_duration_s is not None:
        ended = began + (ended - ensure_utc(run.began_at))
    latest = recorded + (-CLOCK_TOLERANCE if job.finish_time_known else CLOCK_TOLERANCE)
    if not began <= ended < latest:
        return None
    return _naive(ended)


def _complete_recorded(
    session: Session,
    job: PrintJob,
    run: _Run,
    printer: Printer,
    earlier: Sequence[ProductionAttempt],
) -> bool:
    """Fill what a recorded attempt lacks from the run the printer kept.

    Facts PrintStash already measured are kept. An open spool observation
    uses the exact run's final measurement when it arrives. An attempt left
    open, or closed because its print vanished from live status, takes the
    printer's outcome from history.
    """
    if job.source == "manual":
        return False
    reported = run.run
    same_observed_run = (
        printer.provider is PrinterProvider.MOONRAKER
        and job.spool_selection_target is not None
        and reported.run_id is not None
        and spool_consumption.RunIdentity(
            reported.filename, reported.run_id, run.started_at
        ).matches(job)
    )
    changed = False
    if reported.run_id is not None and job.provider_job_id is None:
        job.provider_job_id = reported.run_id
        changed = True
    if job.provider_started_at is None:
        job.provider_started_at = run.started_at
        changed = True
    unseen_ending = (
        job.source == "external"
        and job.error == _DISAPPEARED
        and printer.provider in MONITORING_PROVIDERS
    )
    if reported.observed_duration_s is not None and (
        job.actual_duration_s is None or unseen_ending
    ):
        job.actual_duration_s = round(
            attempt_shares.whole_print(
                earlier, Counter.DURATION, reported.observed_duration_s
            )
        )
        changed = True
    if reported.file_size is not None and job.printer_file_size != reported.file_size:
        job.printer_file_size = reported.file_size
        changed = True
    changed |= direct_prints.keep_slice(job, reported.sliced)
    if job.energy_kwh is None:
        job.energy_kwh = attempt_shares.whole_energy(earlier, reported.energy_kwh)
        changed |= job.energy_kwh is not None
    unknown_dispatch = job.error == dispatch_leases.OUTCOME_UNKNOWN
    unresolved = (
        _history_can_finish(job)
        or job.state is PrintJobState.UPLOADING
        or (job.state is PrintJobState.FAILED and unknown_dispatch)
    )
    if unresolved:
        assert job.id is not None
        vanished = job.error == _DISAPPEARED
        job.error = failure_categories.history_error(printer.provider, reported.status)
        if run.state is PrintJobState.FAILED and job.error is None:
            failure_categories.set_failure_category(
                session,
                job.id,
                failure_categories.from_history_status(
                    printer.provider, reported.status
                ),
            )
        else:
            failure_categories.clear_failure_category(session, job.id)
        PRINT_JOB.enter(job, run.state)
        if (
            unknown_dispatch
            or job.finished_at is None
            or (unseen_ending and run.finished_at is not None)
        ):
            job.finished_at = run.finished_at or run.began_at
            job.finish_time_known = run.finished_at is not None and not (
                reported.cut_short
            )
            if job.finish_time_known:
                production_costing.forget_last_seen(job)
        if run.state is PrintJobState.FAILED and job.dispatch_claimed_at is not None:
            job.retryable = True
        dispatch_leases.release(session, job.id)
        if not (vanished and dispatch_leases.bed_used_since(session, job)):
            dispatch_leases.hold_bed(session, job, printer, part_left=False)
        if job.state is PrintJobState.COMPLETED:
            job.progress = 1.0
        elif printer.provider is PrinterProvider.MOONRAKER:
            spool_consumption.discard_start(session, job.id)
        changed = True
    used_mm = reported.filament_used_mm
    if used_mm is not None:
        if (
            same_observed_run
            and job.state is PrintJobState.COMPLETED
            and run.state is PrintJobState.COMPLETED
            and spool_consumption.stage_import_completion(session, job, used_mm)
        ):
            changed = True
        elif job.filament_used_mm is None:
            used_mm = attempt_shares.whole_print(earlier, Counter.FILAMENT, used_mm)
            job.filament_used_mm = used_mm
            job.filament_used_g = _grams(
                printer.provider,
                used_mm,
                print_results.material_type_for_file(session, job.file_id),
            )
            changed = True
    if not earlier and (ended := _told_end(job, run)) is not None:
        job.finished_at = ended
        job.finish_time_known = True
        production_costing.forget_last_seen(job)
        changed = True
    if unresolved and job.state is PrintJobState.COMPLETED:
        job.filament_g_effective, job.cost = print_results.resolve_completion_cost(
            session, job
        )
    if changed and job.production_rates is not None:
        production_costing.finish_job_cost(job)
    return changed


def _select_runs(
    runs: Sequence[ProviderRun],
    revisions: Mapping[_PrintedFile, LibraryRevision],
    *,
    require_match: bool,
) -> tuple[list[_Run], dict[int, RunImport]]:
    """Only distinct provider IDs can distinguish reports with an identical stored start."""
    selected: list[_Run] = []
    identified = {run.started_at for run in runs if run.run_id is not None}
    seen: set[tuple[datetime, str | None]] = set()
    results: dict[int, RunImport] = {}
    for index, reported in enumerate(runs):
        name = reported.filename.lower()
        revision = revisions.get(_PrintedFile.of(reported))
        if revision is None and require_match:
            continue
        started_at = _naive(reported.started_at)
        key = (started_at, reported.run_id)
        if key in seen or (
            reported.run_id is None and reported.started_at in identified
        ):
            results[index] = RunImport(
                reported, revision.file_id if revision else None, imported=False
            )
            continue
        seen.add(key)
        selected.append(
            _Run(
                index=index,
                run=reported,
                name=name,
                revision=revision,
                state=_STATES[reported.outcome],
                started_at=started_at,
                began_at=_naive(reported.began_at),
                finished_at=_naive(reported.finished_at)
                if reported.finished_at
                else None,
            )
        )
    return selected, results


def _end_known(job: PrintJob | ProductionAttempt) -> bool:
    return job.finished_at is not None and job.error not in (
        dispatch_leases.OUTCOME_UNKNOWN,
        _DISAPPEARED,
    )


def _answered(
    job: PrintJob | ProductionAttempt, last_read: datetime | None, now: datetime
) -> bool:
    """Whether an earlier read, or a person, already settled the bed of this run.

    An end on the printer's clock can lie ahead, so it does not tell when
    PrintStash learned of it.
    """
    if isinstance(job, PrintJob) and job.operator_gate_state in (
        OperatorGateState.RELEASED,
        OperatorGateState.HELD,
    ):
        return True
    on_printer_clock = job.source == "printer_history"
    learned = job.finished_at
    if on_printer_clock or learned is None or learned > now:
        learned = job.created_at
    return last_read is not None and learned <= last_read


def _seen_beginning(job: PrintJob | ProductionAttempt) -> datetime | None:
    """When PrintStash saw this print begin, on its own clock."""
    if job.source not in dispatch_leases.WATCHED_SOURCES:
        return None
    return job.started_at if isinstance(job, PrintJob) else job.observed_started_at


def _hold_newest_bed(
    session: Session,
    printer: Printer,
    selected: Sequence[_Run],
    recorded: Mapping[int, PrintJob | ProductionAttempt],
    ended: Collection[int],
    created: Mapping[Hashable, int],
) -> tuple[int, int] | None:
    """The run that keeps the bed from now on, by its index, and its job.

    A run dated ahead that PrintStash knew already comes back in every read. It
    ran before any other run here, whatever its date says, so it withdraws no hold
    either. ``ended`` holds the indexes of the runs whose end was known before this
    import. Of the prints PrintStash watched, the last is the one it saw begin last.
    """
    now = _naive(utcnow())
    seen = {
        index: moment
        for index, job in recorded.items()
        if (moment := _seen_beginning(job)) is not None
    }
    returned = {
        run.index for run in selected if run.began_at > now and run.index in ended
    }
    candidates = [run for run in selected if run.index not in returned] or selected
    newest = max(
        candidates,
        key=lambda run: (
            seen.get(run.index, run.began_at) if run.began_at > now else run.began_at,
            run.index,
        ),
    )
    if newest.index in seen:
        newest = max(
            (run for run in candidates if run.index in seen),
            key=lambda run: (seen[run.index], run.index),
        )
    sync = session.get(PrinterHistorySync, printer.id)
    last_read = sync.synced_at if sync is not None else None
    job = recorded.get(newest.index)
    if job is None:
        run_key = newest.began_at, newest.run.run_id
        job = session.get_one(PrintJob, created[run_key])
    elif newest.index in ended and _answered(job, last_read, now):
        if newest.began_at > now:
            return None
        job = None
    held = dispatch_leases.hold_bed_of_last_run(
        session,
        printer,
        job if isinstance(job, PrintJob) else None,
        dispatch_leases.LastRunOnBed(
            started_at=newest.began_at,
            finished_at=newest.finished_at,
            read_before=last_read,
            read_at=now,
            seen_at=seen.get(newest.index),
        ),
    )
    return (newest.index, job.id) if held and job and job.id is not None else None


def import_runs(
    session: Session,
    *,
    printer_id: int,
    runs: Sequence[ProviderRun],
    model_id: int | None = None,
    recover_only: bool = False,
) -> list[RunImport]:
    """Record the runs a printer reported, each exactly once.

    ``model_id`` limits the import to that Model's G-code files; without it
    every run is recorded, attributed by filename where one Library revision
    matches. Filenames compare case-insensitively because printers can report
    different casing than was uploaded. Recovery outside the sync window
    can only resolve a watched UltiMaker UUID still outstanding under lock.
    The newest run of a printer-wide import may hold the bed. A Model import
    does not know what the printer ran since, and leaves that to the sync.
    """
    printer = session.get(Printer, printer_id)
    if printer is None:
        raise LookupError(f"printer {printer_id} not found")
    # Serialize imports for this printer before reading its recorded
    # attempts: the writer lock on SQLite, the printer row on PostgreSQL.
    begin_write(session, immediate=True)
    production_attempts.lock_printer(session, printer_id)
    sentinel = (
        ensure_unattributed_artifact(session) if model_id is None and runs else None
    )
    sentinel_model_id = (
        sentinel[1]
        if sentinel is not None
        else session.exec(
            select(col(Model.id)).where(Model.hash == SENTINEL_MODEL_HASH)
        ).one_or_none()
    )
    revisions = _attributed_revisions(
        session,
        {_PrintedFile.of(run) for run in runs},
        model_id,
        sentinel_model_id,
    )
    names = {
        name for run in runs for name in _recorded_names(run.filename, printer.provider)
    }
    logged_names = names | {
        revision.filename.lower() for revision in revisions.values()
    }

    selected, results = _select_runs(
        runs, revisions, require_match=model_id is not None
    )

    # Filenames compare in Python: SQLite's lower() folds ASCII only. An
    # attempt that finished before the oldest reported run cannot be one.
    oldest = min((min(run.started_at, run.began_at) for run in selected), default=None)
    provider_ids = {run.run.run_id for run in selected if run.run.run_id is not None}
    stable_ids = (
        provider_ids if printer.provider is PrinterProvider.ULTIMAKER else set()
    )
    recorded: list[PrintJob | ProductionAttempt] = (
        [
            job
            for job in session.exec(
                select(PrintJob)
                .where(PrintJob.printer_id == printer_id)
                .where(
                    col(PrintJob.provider_job_id).in_(stable_ids)
                    if recover_only
                    else or_(
                        col(PrintJob.provider_job_id).in_(stable_ids)
                        if stable_ids
                        else False,
                        col(PrintJob.finished_at).is_(None),
                        col(PrintJob.finished_at) >= oldest - CLOCK_TOLERANCE,
                        col(PrintJob.provider_started_at) >= oldest - CLOCK_TOLERANCE,
                        (col(PrintJob.start_requested_at) >= oldest - CLOCK_ERROR_LIMIT)
                        & col(PrintJob.provider_started_at).is_(None),
                    )
                )
                .where(
                    live(PrintJob),
                    PrintJob.state != PrintJobState.QUEUED,
                    col(PrintJob.error).is_distinct_from(
                        "operator_confirmed_not_printed"
                    ),
                )
                .order_by(col(PrintJob.id))
                .with_for_update()
            )
            if job.remote_filename.lower()
            in (logged_names if job.source == "manual" else names)
            or job.provider_job_id in provider_ids
        ]
        if oldest is not None
        else []
    )
    if oldest is not None:
        # An archived execution can still gain evidence after its PrintJob has
        # been dispatched again (possibly on a different printer). Confirmed
        # manual history also retains its match across later imports.
        archived = [
            attempt
            for attempt in session.exec(
                select(ProductionAttempt)
                .where(
                    ProductionAttempt.printer_id == printer_id,
                    or_(
                        ~col(ProductionAttempt.is_current),
                        production_attempts.finished_outside_history(),
                        (col(ProductionAttempt.source) == "manual")
                        & col(ProductionAttempt.provider_started_at).is_not(None),
                    ),
                    col(ProductionAttempt.provider_job_id).in_(stable_ids)
                    if recover_only
                    else or_(
                        col(ProductionAttempt.provider_job_id).in_(stable_ids)
                        if stable_ids
                        else False,
                        col(ProductionAttempt.finished_at).is_(None),
                        col(ProductionAttempt.finished_at) >= oldest - CLOCK_TOLERANCE,
                        col(ProductionAttempt.provider_started_at)
                        >= oldest - CLOCK_TOLERANCE,
                    ),
                )
                .order_by(col(ProductionAttempt.id))
            )
            if attempt.remote_filename.lower()
            in (
                logged_names
                if attempt.source is ProductionAttemptSource.MANUAL
                else names
            )
            or attempt.provider_job_id in provider_ids
        ]
        confirmed_manual_ids = {row.job_id for row in archived if row.is_current}
        recorded = [row for row in recorded if row.id not in confirmed_manual_ids]
        # For a tied match, prefer the row with its own execution identity.
        recorded = [*archived, *recorded]
    pairs = _pair_recorded_attempts(selected, recorded, printer.provider)
    if recover_only:
        selected = [
            run
            for run in selected
            if (job := pairs.get(run.index)) is not None
            and job.provider_job_id == run.run.run_id
            and job.source == "external"
            and (job.error == _DISAPPEARED or job.state in production_attempts.ACTIVE)
        ]
    ended = {index for index, job in pairs.items() if _end_known(job)}
    paired_jobs = [job for job in pairs.values() if isinstance(job, PrintJob)]
    dispatch_leases.lock_stock_settlement(session, paired_jobs)
    resumed_from = attempt_shares.before_current(
        session, [job.id for job in paired_jobs if job.id is not None]
    )

    attributed_ids = {run.file_id for run in selected if run.file_id is not None}
    metadata = (
        {
            row.file_id: row
            for row in session.exec(
                select(Metadata).where(col(Metadata.file_id).in_(attributed_ids))
            )
        }
        if attributed_ids
        else {}
    )

    newly_completed_file_ids: set[int] = set()
    new_jobs: list[tuple[PrintJob, ProviderRun]] = []
    recorded_reports: dict[int, tuple[ReportedSpool, ...]] = {}
    recorded_runs: dict[int, tuple[PrintJob, ProviderRun, bool]] = {}
    terminal_receipts: dict[int, int | None] = {}
    changed_attempts: set[int] = set()
    new_reports: dict[tuple[datetime, str | None], tuple[ReportedSpool, ...]] = {}
    profiles = None
    for run in selected:
        recorded_job = pairs.get(run.index)
        run = _facts_about(run, recorded_job)
        reported = run.run
        if (
            printer.provider is PrinterProvider.ULTIMAKER
            and recorded_job is not None
            and recorded_job.remote_filename.lower() != run.name
        ):
            run = replace(run, revision=None)
        report = _reported_spools(reported)
        if isinstance(recorded_job, ProductionAttempt):
            was_completed = recorded_job.state is PrintJobState.COMPLETED
            updated = production_attempts.reconcile_history(
                session, recorded_job, reported, run.state, report
            )
            if (
                recorded_job.source is ProductionAttemptSource.VAULT
                and recorded_job.state is PrintJobState.COMPLETED
                and not was_completed
                and recorded_job.file_id is not None
            ):
                newly_completed_file_ids.add(recorded_job.file_id)
            if updated and recorded_job.id is not None:
                changed_attempts.add(recorded_job.id)
            results[run.index] = RunImport(
                reported, run.file_id, imported=False, updated=updated
            )
            continue
        if recorded_job is not None and report:
            # The same physical run: its report belongs to the attempt that
            # recorded it, whichever Model that attempt is on.
            assert recorded_job.id is not None
            recorded_reports[recorded_job.id] = report
        elif report:
            new_reports[run.began_at, reported.run_id] = report
        if recorded_job is not None:
            assert recorded_job.id is not None
            end_observed = run.index in ended
            was_completed = recorded_job.state is PrintJobState.COMPLETED
            updated = _complete_recorded(
                session,
                recorded_job,
                run,
                printer,
                resumed_from.get(recorded_job.id, []),
            )
            if (
                recorded_job.source == "vault"
                and recorded_job.state is PrintJobState.COMPLETED
                and not was_completed
            ):
                newly_completed_file_ids.add(recorded_job.file_id)
            attach = (
                recorded_job.model_id == sentinel_model_id
                and run.file_id is not None
                and run.model_id is not None
            )
            if attach:
                # Live tracking recorded this run without knowing its
                # revision. Attach that attempt instead of counting the run
                # twice.
                assert run.file_id is not None and run.model_id is not None
                recorded_job.file_id = run.file_id
                recorded_job.model_id = run.model_id
            recorded_runs[recorded_job.id] = (recorded_job, reported, end_observed)
            if (
                recorded_job.spool_selection_target is not None
                and recorded_job.source != "manual"
                and recorded_job.state is run.state
                and recorded_job.error not in _OPERATIONAL_FAILURES
            ):
                terminal_receipts[recorded_job.id] = (
                    spool_receipts.current_finalized_id(session, recorded_job)
                )
            if attach or updated:
                recorded_job.updated_at = utcnow()
                session.add(recorded_job)
            results[run.index] = RunImport(
                reported, run.file_id, imported=attach, updated=updated
            )
            continue

        if run.file_id is None:
            assert sentinel is not None
            file_id, job_model_id = sentinel
        else:
            assert run.model_id is not None
            file_id, job_model_id = run.file_id, run.model_id
        md = metadata.get(run.file_id) if run.file_id is not None else None
        used_mm = reported.filament_used_mm
        job = PrintJob(
            printer_id=printer_id,
            file_id=file_id,
            model_id=job_model_id,
            remote_filename=reported.filename,
            state=run.state,
            error=failure_categories.history_error(printer.provider, reported.status),
            source="printer_history",
            provider_job_id=reported.run_id,
            provider_started_at=run.started_at,
            started_at=run.began_at,
            finished_at=run.finished_at,
            start_time_known=True,
            finish_time_known=run.finished_at is not None and not reported.cut_short,
            progress=1.0 if run.state is PrintJobState.COMPLETED else 0.0,
            actual_duration_s=reported.observed_duration_s,
            filament_used_mm=used_mm,
            filament_used_g=_grams(
                printer.provider, used_mm, md.material_type if md else None
            ),
            energy_kwh=reported.energy_kwh,
            printer_file_size=reported.file_size,
            printer_file_seconds=reported.sliced.seconds,
            printer_file_filament_mm=reported.sliced.filament_mm,
            artifact_evidence="vault" if run.file_id is not None else "metadata_only",
        )
        if job.state is PrintJobState.COMPLETED:
            if profiles is None:
                profiles = cost_profiles(session)
            job.filament_g_effective, job.cost = print_results.completion_cost(
                job, md, profiles
            )
        new_jobs.append((job, reported))
        results[run.index] = RunImport(reported, run.file_id, imported=True)

    identities = insert_audited_rows(
        session,
        [job for job, _status in new_jobs],
        (PrintJob.started_at, PrintJob.provider_job_id),
    )
    for job, reported in new_jobs:
        job.id = identities[job.started_at, reported.run_id]
        if job.state is PrintJobState.FAILED and job.error is None:
            failure_categories.set_failure_category(
                session,
                job.id,
                failure_categories.from_history_status(
                    printer.provider, reported.status
                ),
            )
    production_attempts.stage_history(
        session, printer, recorded_runs, new_jobs, terminal_receipts=terminal_receipts
    )
    if changed_attempts:
        from app.modules.printing.expenses import jobs as settlement_jobs

        settlement_jobs.request_history(session, changed_attempts)
    print_spools.stage_reports(
        session,
        {
            **recorded_reports,
            **{identities[key]: report for key, report in new_reports.items()},
        },
    )
    if selected and model_id is None and not recover_only:
        held = _hold_newest_bed(session, printer, selected, pairs, ended, identities)
        if held is not None:
            index, holder = held
            results[index] = replace(results[index], holds_bed_as=holder)
    session.commit()

    if newly_completed_file_ids and auto_mark_known_good_enabled(session):
        print_results.mark_known_good(session, newly_completed_file_ids)

    if any(result.imported or result.updated for result in results.values()):
        nudge_projection()
    return [results[index] for index in sorted(results)]


HISTORY_PAGE_SIZE = 100
# A Model import reads the printer's whole history (a superuser asks for it,
# rarely): up to this many runs, oldest first.
MODEL_IMPORT_MAX_PAGES = 50


class HistoryUnsupported(Exception):
    """The printer's provider keeps no history PrintStash can read."""


async def read_history(
    client: PrintHistoryClient, *, since: datetime | None, max_pages: int
) -> list[ProviderRun]:
    """Every finished run after ``since``, oldest first, up to the page cap."""
    runs: list[ProviderRun] = []
    cursor = HistoryCursor(since)
    for _page in range(max_pages):
        page = await cursor.read(client, limit=HISTORY_PAGE_SIZE)
        runs.extend(page.runs)
        if page.complete or not page.runs:
            break
        cursor = cursor.advance(page.runs)
    return runs


async def import_print_jobs_from_printer(
    *,
    model_id: int,
    printer_id: int,
    client: object,
    capabilities: ProviderCapabilities,
) -> list[ImportedPrintJobRead]:
    """Import the runs of this Model's G-code files from a printer's history.

    Each reported run becomes one attempt, so reprints of one file are kept
    apart. A run is identified by its time on the printer and, where the
    provider has one, its run ID; neither alone, because providers reuse IDs.
    """
    if not capabilities.supports(Capability.PRINT_HISTORY) or not isinstance(
        client, PrintHistoryClient
    ):
        raise HistoryUnsupported()
    runs = await read_history(client, since=None, max_pages=MODEL_IMPORT_MAX_PAGES)
    return await asyncio.to_thread(
        _import_for_model,
        runs,
        model_id=model_id,
        printer_id=printer_id,
    )


def _import_for_model(
    runs: list[ProviderRun],
    *,
    model_id: int,
    printer_id: int,
) -> list[ImportedPrintJobRead]:
    """Persist fetched history in a worker-owned synchronous session."""
    with get_session_factory().scoped_session() as session:
        return [
            result.as_read()
            for result in import_runs(
                session,
                printer_id=printer_id,
                runs=runs,
                model_id=model_id,
            )
        ]
