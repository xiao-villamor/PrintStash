"""The body of one Job attempt, identical under every engine.

An engine calls ``execute_job(job_id, attempt, runner)`` for each execution
it runs. The body re-reads the Job, declines a superseded attempt, waits out a
restore fence, runs the definition's steps and records the outcome. Every
decision taken from changing state goes through ``runner.run`` so a durable
engine replays the same path on recovery.
"""

from __future__ import annotations

import contextvars
import heapq
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from threading import Lock
from typing import Any

from sqlalchemy import bindparam
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlmodel import Session, col, select

from app.core.cancellation import OperationCancelled, cancellation_scope
from app.core.config import settings
from app.core.execution_scope import ExecutionIdentity, execution_scope
from app.core.logging import get_logger
from app.core.time import ensure_utc, utcnow
from app.core.work_priority import priority_scope
from app.db.models import ACTIVE_JOB_STATES, Job, JobKind, JobState, WorkPriority
from app.db.session import get_session_factory

from . import catalog as catalog_module
from .contracts import (
    BoundedBacklogSource,
    InteractiveBacklogSource,
    JobOutcome,
    PrioritizedWorkSource,
    RetryPolicy,
    Step,
    StepRunner,
    no_hook,
)
from .jobs import Settlement, failure_of, jobs
from .sources import ScheduleSource

logger = get_logger(__name__)

_ADMISSION_WAIT_MAX_S = 30.0
# Cache only the query shape. Every forced cancellation checkpoint reads fresh
# state; progress payloads, timestamps, and ORM objects are unnecessary for
# authority.
_WITHDRAWAL_QUERY = select(Job.state, Job.attempts, Job.execution_epoch).where(
    Job.id == bindparam("withdrawal_job_id")
)
# How old an answer a step's paced checkpoint may be given. Steps that only
# wait (for a worker, a permit, a lane) each probe twice a second; one read
# for all of them, no older than this, replaces one read each.
_WATCH_SECONDS = 0.25
# Claiming an attempt and recording its outcome are the runner's bookkeeping,
# not the Job's work. A write the database refuses for a moment (a busy SQLite
# file, a PostgreSQL restart) is retried here: left to fail, it ends the
# execution in error, and the reconciler then fails a Job whose work succeeded.
# Both are idempotent: the claim only moves forward, the first settlement wins.
BOOKKEEPING_RETRY = RetryPolicy(
    max_attempts=5,
    interval_seconds=1.0,
    backoff_rate=2.0,
    retry_on=(OperationalError, InterfaceError, PoolTimeoutError),
)


def _next_alarm(
    session: Session, source: ScheduleSource, *, now: datetime, job_id: str
) -> datetime | None:
    """An empty schedule only gains work when its next occurrence arrives."""
    if source.settlement_cron is None or session.get_bind().dialect.name != "sqlite":
        return None
    try:
        # Fence the decision with the terminal write. A faulty calendar
        # must not roll back discovery for this Job or its dependents.
        with session.begin_nested():
            due = source.covered_until(session, now=now)
            if (
                due is not None
                and (due - now).total_seconds()
                <= settings.jobs_reconcile_interval_seconds
                and not jobs.any_active(session, (source.definition,), besides=job_id)
            ):
                return due
    except SQLAlchemyError, ValueError:
        logger.exception(
            "could not check the next occurrence", extra={"job_id": job_id}
        )
    return None


class StepOutcome(StrEnum):
    """What one checkpointed step attempt came to; the checkpoint records it."""

    DONE = "done"
    CANCELLED = "cancelled"
    # A restore holds the fence: the step waits and is admitted again later.
    DEFERRED = "deferred"


@dataclass
class ExecutionContext:
    """The ``JobContext`` a step receives."""

    job_id: str
    definition: JobKind
    subject_key: str
    priority: WorkPriority
    execution_id: str
    attempt: int
    execution_epoch: str
    started: float = field(default_factory=time.monotonic, repr=False, compare=False)
    # Reports held back since the last write, oldest first.
    _held: list[dict[str, Any]] = field(
        default_factory=list, init=False, repr=False, compare=False
    )
    _lock: Lock = field(default_factory=Lock, init=False, repr=False, compare=False)
    # What this execution knows it has already written. Both live in memory
    # only: an execution recovered after a crash settles in full again.
    _ended: bool = field(default=False, init=False, repr=False, compare=False)
    # Whether the flusher has been asked to write this attempt's held reports.
    _watched: bool = field(default=False, init=False, repr=False, compare=False)
    _cleaned: bool = field(default=False, init=False, repr=False, compare=False)

    def _take_held(self) -> list[dict[str, Any]]:
        with self._lock:
            held, self._held = self._held, []
        return held

    def update(self, **fields: Any) -> None:
        with self._lock:
            due = self.started + settings.jobs_progress_hold_seconds
            if time.monotonic() < due:
                self._held.append(fields)
                watch = not self._watched
                self._watched = True
            else:
                watch = None
                held, self._held = self._held, []
        if watch is not None:
            if watch:
                # Written when the hold ends even if the step never reports
                # again: a step blocked on a slow download still shows what it
                # had done before it blocked.
                _flusher.watch(self, due)
            return
        jobs.update(
            self.job_id,
            expected_attempt=self.attempt,
            expected_epoch=self.execution_epoch,
            earlier=held,
            **fields,
        )

    def flush_due(self) -> None:
        """Write held reports once the attempt has run long enough to be watched."""
        with self._lock:
            if (
                not self._held
                or time.monotonic() - self.started < settings.jobs_progress_hold_seconds
            ):
                return
            held, self._held = self._held, []
        jobs.update(
            self.job_id,
            expected_attempt=self.attempt,
            expected_epoch=self.execution_epoch,
            earlier=held[:-1],
            **held[-1],
        )

    def finish(self, outcome: JobOutcome, **fields: Any) -> None:
        self._end(outcome, cleanup=False, **fields)

    def settle(self, outcome: JobOutcome, **fields: Any) -> None:
        self._end(outcome, cleanup=True, **fields)

    def _end(
        self,
        outcome: JobOutcome,
        *,
        cleanup: bool,
        error: str | None = None,
        **fields: Any,
    ) -> Settlement | None:
        """One transaction for what this attempt's end owes.

        The terminal write, the subject's failure hook and the dirty stamps of
        the sources its completion nudges commit together; with ``cleanup``,
        so does the definition's settled cleanup. The passes are queued once
        that commit is durable.
        """
        from .submission import nudge, queue_stamped, stamp

        catalog = catalog_module.get_catalog()
        definition = catalog.definition(self.definition)
        passes: list[JobKind] = []
        alarm: datetime | None = None

        def stamp_completion(session: Session) -> None:
            nonlocal alarm
            now = utcnow()
            sources = {
                source
                for source in definition.completion_nudges
                if catalog.definition(source).admission(session) is None
            }
            if definition.source is None:
                # A requested Job only has siblings for the pass to submit.
                refill = jobs.awaits_submission(
                    session, definition.name, besides=self.job_id
                )
            else:
                # Claim refills prioritized interactive queues. When a
                # successful settlement still has a submitted successor, let
                # that claim discover the next batch. Keep failure, the tail,
                # and backfill settlement as their own wakeups.
                refill = not (
                    outcome is JobOutcome.COMPLETED
                    and self.priority is WorkPriority.INTERACTIVE
                    and isinstance(definition.source, PrioritizedWorkSource)
                    and jobs.has_submitted_interactive_queue(session, definition.name)
                )
            if outcome is JobOutcome.COMPLETED and isinstance(
                definition.source, ScheduleSource
            ):
                alarm = _next_alarm(
                    session, definition.source, now=now, job_id=self.job_id
                )
                refill = alarm is None
            if refill:
                sources.add(definition.name)
            yielding = catalog.yielding_to(definition.name)
            if (
                yielding
                and self.priority is WorkPriority.INTERACTIVE
                and not jobs.any_active(
                    session,
                    (definition.name,),
                    besides=self.job_id,
                    priority=WorkPriority.INTERACTIVE,
                )
            ):
                # The last interactive Job to end releases the work that
                # yielded to it.
                sources.update(yielding)
            held = catalog.held_by_additions
            adding = (
                definition.adds_to_library or not sources.isdisjoint(held)
            ) and jobs.any_active(session, catalog.additions, besides=self.job_id)
            if definition.adds_to_library and not adding:
                # The last addition to end releases the work that held back.
                sources.update(held)
            if adding:
                # A yielding source can still be waiting for an addition.
                # Paced work looks again on its own until that final release.
                sources.difference_update(held)
                if (
                    sources == {definition.name}
                    and outcome is JobOutcome.COMPLETED
                    and self.priority is WorkPriority.INTERACTIVE
                    and definition.batch_interactive_discovery
                    and session.get_bind().dialect.name == "sqlite"
                    and isinstance(definition.source, BoundedBacklogSource)
                    and not jobs.any_active(
                        session, (definition.name,), besides=self.job_id
                    )
                    and definition.source.backlog_empty(session, now=now)
                ):
                    # The SQLite writer excludes concurrent changes until this
                    # settlement commits. Nothing needs repair or discovery.
                    # A later arrival still brings its own transactional nudge.
                    return
            for source in sorted(sources):
                if stamp(session, source, now=now):
                    passes.append(source)

        owes_cleanup = definition.on_settled is not no_hook
        settlement = jobs.settle(
            self.job_id,
            self.attempt,
            outcome,
            execution_epoch=self.execution_epoch,
            on_failure=definition.on_failure,
            on_settled=definition.on_settled if cleanup and owes_cleanup else None,
            on_transition=stamp_completion,
            error=error,
            earlier=self._take_held(),
            **fields,
        )
        if settlement is None:
            return None
        if settlement.transitioned:
            queue_stamped(passes)
            if alarm is not None:
                # The discovery pass may have died before setting its timer.
                # Rearm the exact instant, or catch up if the commit crossed it.
                now = utcnow()
                delay = (alarm - now).total_seconds()
                nudge(definition.name, now=now, delay=delay if delay > 0 else None)
            self._ended = True
        if settlement.cleaned or not owes_cleanup:
            self._cleaned = True
        return settlement

    @property
    def ended(self) -> bool:
        """Whether a write of this execution made the Job terminal."""
        return self._ended

    @property
    def cleaned(self) -> bool:
        """Whether the settled cleanup committed (or the definition has none)."""
        return self._cleaned

    def cancelled(self) -> bool:
        return _withdrawn(self.job_id, self.attempt, self.execution_epoch)

    def nudge(self, source: JobKind) -> None:
        from .submission import nudge

        nudge(source)


class _HeldProgressFlusher:
    """Writes held progress when its hold ends, for every attempt in the process.

    One thread, started when something is first held and gone again after a
    while with nothing to do. An attempt that ends inside its hold has already
    carried its reports into its terminal write; its turn here finds nothing.
    """

    _IDLE_SECONDS = 30.0

    def __init__(self) -> None:
        self._wake = threading.Condition()
        self._due: list[tuple[float, int, contextvars.Context, ExecutionContext]] = []
        self._sequence = 0
        self._thread: threading.Thread | None = None

    def watch(self, context: ExecutionContext, due: float) -> None:
        with self._wake:
            self._sequence += 1
            # The caller's context carries its session factory to the write.
            heapq.heappush(
                self._due, (due, self._sequence, contextvars.copy_context(), context)
            )
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name="work-progress-flush", daemon=True
                )
                self._thread.start()
            self._wake.notify()

    def forget(self) -> None:
        with self._wake:
            self._due.clear()

    def _run(self) -> None:
        while True:
            with self._wake:
                while not self._due or self._due[0][0] > time.monotonic():
                    timeout = (
                        self._due[0][0] - time.monotonic()
                        if self._due
                        else self._IDLE_SECONDS
                    )
                    if not self._wake.wait(timeout) and not self._due:
                        self._thread = None
                        return
                _due, _sequence, caller, context = heapq.heappop(self._due)
            try:
                caller.run(context.flush_due)
            except Exception:  # noqa: BLE001 - progress is display only
                logger.exception(
                    "held progress was not written", extra={"job_id": context.job_id}
                )


_flusher = _HeldProgressFlusher()


def forget_held_progress() -> None:
    """Drop every pending flush. For a process whose database was replaced."""
    _flusher.forget()


def _withdrawn(
    job_id: str, attempt: int | None = None, execution_epoch: str | None = None
) -> bool:
    """Whether this execution is cancelled, missing or superseded."""
    with get_session_factory().scoped_session() as session:
        # A typed scalar read needs no ORM execution/identity-map machinery.
        # Keep the factory and the fresh, short transaction for every probe.
        row = (
            session.connection()
            .execute(_WITHDRAWAL_QUERY, {"withdrawal_job_id": job_id})
            .first()
        )
        if row is None:
            return True
        state, current_attempt, current_epoch = row
        return (
            state is JobState.CANCELLED
            or attempt is not None
            and (
                current_attempt != attempt
                or state is JobState.QUEUED
                or current_epoch != execution_epoch
            )
        )


def _is_withdrawn(
    row: tuple[JobState, int, str] | None, attempt: int, execution_epoch: str
) -> bool:
    if row is None:
        return True
    state, current_attempt, current_epoch = row
    return (
        state is JobState.CANCELLED
        or current_attempt != attempt
        or state is JobState.QUEUED
        or current_epoch != execution_epoch
    )


class _WithdrawalWatch:
    """One read answers the paced checkpoints of every step this process runs.

    A step registers its attempt for as long as it runs. A paced checkpoint
    takes the last answer read for it when that is recent enough, and
    otherwise reads every registered attempt at once. Only waiting is served
    from here: a forced checkpoint, the one that guards a publication, reads
    its own Job afresh.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        # (job id, attempt, epoch) -> the last answer read, if any
        self._attempts: dict[tuple[str, int, str], bool | None] = {}
        self._read_at = 0.0
        self._reading = False

    def add(self, job_id: str, attempt: int, execution_epoch: str) -> None:
        with self._lock:
            self._attempts[(job_id, attempt, execution_epoch)] = None

    def remove(self, job_id: str, attempt: int, execution_epoch: str) -> None:
        with self._lock:
            self._attempts.pop((job_id, attempt, execution_epoch), None)

    def withdrawn(self, job_id: str, attempt: int, execution_epoch: str) -> bool:
        key = (job_id, attempt, execution_epoch)
        with self._lock:
            answer = self._attempts[key]
            fresh = time.monotonic() - self._read_at < _WATCH_SECONDS
            if answer is not None and (fresh or self._reading):
                # Recent enough, or another step is already reading for all.
                return answer
            waiting = list(self._attempts)
            self._reading = True
        # Never read with the lock held: a step that probes inside its own
        # transaction would wait for the lock while this read waits for a
        # connection that step holds.
        try:
            rows = self._read({job_id for job_id, _attempt, _epoch in waiting})
        finally:
            with self._lock:
                self._reading = False
        answers = {
            (job_id, attempt, epoch): _is_withdrawn(rows.get(job_id), attempt, epoch)
            for job_id, attempt, epoch in waiting
        }
        with self._lock:
            for registered, verdict in answers.items():
                if registered in self._attempts:
                    self._attempts[registered] = verdict
            self._read_at = time.monotonic()
        return answers[key]

    @staticmethod
    def _read(job_ids: set[str]) -> dict[str, tuple[JobState, int, str]]:
        with get_session_factory().scoped_session() as session:
            return {
                job_id: (state, attempts, epoch)
                for job_id, state, attempts, epoch in session.connection().execute(
                    select(
                        col(Job.id),
                        col(Job.state),
                        col(Job.attempts),
                        col(Job.execution_epoch),
                    ).where(col(Job.id).in_(sorted(job_ids)))
                )
            }


_watch = _WithdrawalWatch()


def _begin(job_id: str, attempt: int, execution_epoch: str) -> dict[str, str] | None:
    """Claim the attempt: ``None`` when it is superseded or the Job is settled.

    The claim is the checkpoint a durable engine replays, so it returns plain
    strings; ``execute_job`` parses them back into the Job's typed identity.
    """
    with get_session_factory().scoped_session() as session:
        row = jobs.lock_execution(
            session, job_id, epoch=execution_epoch, states=ACTIVE_JOB_STATES
        )
        if row is None:
            return None
        if row.attempts > attempt:
            return None
        now = utcnow()
        if row.started_at is None:
            from app.core.metrics import record_queue_wait

            # Enqueue to first start: polling, lane slots and admission.
            record_queue_wait(
                row.kind.value, (now - ensure_utc(row.created_at)).total_seconds()
            )
        starting = row.state is not JobState.RUNNING
        row.attempts = max(row.attempts, attempt)
        row.submitted_epoch = execution_epoch
        row.state = JobState.RUNNING
        row.started_at = row.started_at or now
        row.updated_at = now
        # Read before the commit expires the row: reading it afterwards is a
        # second transaction.
        claim = {
            "kind": row.kind.value,
            "subject_key": row.subject_key,
            "priority": row.priority.value,
        }
        session.add(row)
        check_after_commit: JobKind | None = None
        if row.priority is WorkPriority.INTERACTIVE:
            from .submission import nudge_after_commit

            catalog = catalog_module.get_catalog()
            definition = catalog.definition(row.kind)
            sqlite = session.get_bind().dialect.name == "sqlite"
            batched = sqlite and definition.batch_interactive_discovery
            if batched:
                session.flush()
            yielding = catalog.yielding_to(definition.name)
            drained = False
            if starting and yielding:
                if sqlite:
                    drained = not catalog.interactive_waiting(
                        session, definition.name, now=now, queue_locked=True
                    )
                    if drained:
                        for source in yielding:
                            nudge_after_commit(session, source)
                else:
                    # Concurrent PostgreSQL claims can each see the other
                    # Job as queued until both writes commit.
                    check_after_commit = definition.name
            if isinstance(definition.source, PrioritizedWorkSource):
                # The last claim already checked queued Jobs and unpublished
                # intent under SQLite's writer. New arrivals bring their own
                # nudge. Settlement still wakes discovery for backfill.
                if not (
                    batched
                    and drained
                    and isinstance(definition.source, InteractiveBacklogSource)
                ):
                    nudge_after_commit(session, definition.name)
        session.commit()

    if check_after_commit is not None:
        _wake_yielding_after_claim(check_after_commit)
    return claim


def _wake_yielding_after_claim(name: JobKind) -> None:
    """Check the committed queue before sending a best-effort wakeup."""
    from .submission import nudge

    catalog = catalog_module.get_catalog()
    try:
        with get_session_factory().scoped_session() as session:
            if catalog.interactive_waiting(session, name, now=utcnow()):
                return
        for source in catalog.yielding_to(name):
            nudge(source)
    except Exception:  # noqa: BLE001 - settlement and the tick recover this hint
        logger.exception(
            "interactive claim wakeup failed", extra={"source": name.value}
        )


def _run_step(step: Step, context: ExecutionContext, *, mutating: bool) -> str:
    """One admitted step attempt; returns a ``StepOutcome`` value.

    A step of a mutating definition is a write-capable operation for
    maintenance purposes: a restore drains it like any other mutation, and a
    step that cannot be admitted (a restore holds the fence) is deferred, not
    failed. What the step itself returns is not kept: its effects are in the
    domain, and the Job's status is what it reported.
    """
    from app.core.metrics import record_step
    from app.runtime.maintenance import begin_mutating_operation, end_mutating_operation

    if mutating and not begin_mutating_operation():
        # A withdrawn attempt ends here rather than wait out the restore.
        if _withdrawn(context.job_id, context.attempt, context.execution_epoch):
            return StepOutcome.CANCELLED.value
        return StepOutcome.DEFERRED.value
    started = time.monotonic()
    try:
        definition = catalog_module.get_catalog().definition(context.definition)
        with get_session_factory().scoped_session() as session:
            # A read is the whole check: the session ends before the step
            # runs, so a row lock taken here protected nothing and only made
            # every step queue behind the database's single writer.
            if not jobs.owns_execution(
                session,
                context.job_id,
                epoch=context.execution_epoch,
                attempt=context.attempt,
                state=JobState.RUNNING,
            ):
                return StepOutcome.CANCELLED.value
            refused = definition.admission(session)
        if refused is not None:
            context.finish(JobOutcome.CANCELLED, error=refused, retryable=False)
            return StepOutcome.CANCELLED.value

        def withdrawn() -> bool:
            # The probe is the one thing a long step is sure to keep calling,
            # so it is also what lets held progress out.
            context.flush_due()
            return _withdrawn(context.job_id, context.attempt, context.execution_epoch)

        def waiting() -> bool:
            context.flush_due()
            return _watch.withdrawn(*attempt)

        attempt = (context.job_id, context.attempt, context.execution_epoch)
        _watch.add(*attempt)
        try:
            with (
                cancellation_scope(withdrawn, idle=waiting),
                priority_scope(context.priority),
                execution_scope(
                    ExecutionIdentity(
                        job_id=context.job_id,
                        execution_id=context.execution_id,
                        definition=context.definition.value,
                    )
                ),
            ):
                step.fn(context)
        finally:
            _watch.remove(*attempt)
    except OperationCancelled:
        record_step(
            context.definition, step.name, "cancelled", time.monotonic() - started
        )
        return StepOutcome.CANCELLED.value
    except BaseException:
        record_step(context.definition, step.name, "error", time.monotonic() - started)
        raise
    finally:
        if mutating:
            end_mutating_operation()
    record_step(context.definition, step.name, "ok", time.monotonic() - started)
    return StepOutcome.DONE.value


def _settle(context: ExecutionContext, error: str | None) -> None:
    """Record the attempt's outcome and nudge whoever waits on completion.

    A step may already have finished the Job (a recorded failure, a partial
    completion); the first terminal write wins and already carried the
    completion stamps. What is still owed is written in one transaction: the
    terminal write if no step made it, and the definition's settled cleanup if
    it has one and no step ran it. Nothing owed means no transaction at all.
    An execution recovered after a crash knows none of this and settles in
    full; every part is idempotent.
    """
    if context.ended and context.cleaned:
        return
    recovered = not context.ended
    settlement = context._end(
        JobOutcome.COMPLETED if error is None else JobOutcome.FAILED,
        cleanup=True,
        error=error,
    )
    if settlement is None:
        return
    definition = catalog_module.get_catalog().definition(context.definition)
    if not context.cleaned:
        jobs.reconcile_settled_attempt(
            context.job_id,
            context.attempt,
            definition.on_settled,
            execution_epoch=context.execution_epoch,
        )
    if recovered and not settlement.transitioned:
        # An earlier execution ended the Job; whether it queued its passes is
        # not known here, and a repeated nudge costs one covered stamp.
        from .submission import nudge

        held = (
            catalog_module.get_catalog().held_by_additions
            if definition.adds_to_library
            else ()
        )
        for source in dict.fromkeys(
            (definition.name, *definition.completion_nudges, *held)
        ):
            nudge(source)


def execute_job(
    job_id: str, attempt: int, runner: StepRunner, *, execution_epoch: str | None = None
) -> None:
    """Run one attempt of ``job_id`` to its recorded outcome."""
    if execution_epoch is None:
        return
    begun = runner.run(
        f"work.begin#{attempt}",
        lambda: _begin(job_id, attempt, execution_epoch),
        BOOKKEEPING_RETRY,
    )
    if begun is None:
        return
    definition = catalog_module.get_catalog().definition(JobKind(begun["kind"]))
    if definition.adds_to_library:
        # Models start landing: paced work derives them as they do.
        from .submission import queue_pass

        for source in catalog_module.get_catalog().paced_during_additions:
            queue_pass(source, delay=settings.jobs_paced_discovery_seconds)
    subject_key = begun["subject_key"]
    context = ExecutionContext(
        job_id=job_id,
        definition=definition.name,
        subject_key=subject_key,
        priority=WorkPriority(begun["priority"]),
        execution_id=f"{job_id}:{execution_epoch}:{attempt}",
        attempt=attempt,
        execution_epoch=execution_epoch,
    )
    error: str | None = None
    try:
        for step in definition.steps:
            wait = 1.0
            while True:
                outcome = StepOutcome(
                    runner.run(
                        step.name,
                        lambda step=step: _run_step(
                            step, context, mutating=definition.mutating
                        ),
                        step.retry,
                    )
                )
                if outcome is not StepOutcome.DEFERRED:
                    break
                runner.sleep(wait)
                wait = min(wait * 2, _ADMISSION_WAIT_MAX_S)
            if outcome is StepOutcome.CANCELLED:
                return
    except BaseException as exc:
        if runner.is_cancellation(exc):
            raise
        if not isinstance(exc, Exception):
            raise
        logger.exception(
            "job step failed", extra={"job_id": job_id, "kind": definition.name.value}
        )
        # An exception with no message still names what failed.
        error = failure_of(exc)
    runner.run("work.settle", lambda: _settle(context, error), BOOKKEEPING_RETRY)
