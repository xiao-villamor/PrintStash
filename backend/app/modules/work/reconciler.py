"""The reconciler: the load-bearing path that makes background work converge.

Every guarantee that work eventually happens lives here. A pass over one
definition does two bounded things, in order, over one captured ``now``:

1. **Repair.** For each non-terminal Job, ``decide`` compares the Job with the
   engine's evidence about its current attempt and returns one verdict:
   submit the first attempt, leave it alone, interrupt it (the execution was
   lost, superseded by an upgrade, or stranded on a dead executor) and
   resubmit it, fail it (resubmits exhausted, or the engine failed it), or
   complete it (the engine finished but the terminal write was lost).
2. **Discover.** A definition with a source asks it for pending subjects,
   creates one Job per subject that has no active Job, and submits them, up to
   the smaller of the batch size and the lane's headroom.

A pass is single-flight per definition through the cursor claim, and it re-runs
itself while nudges arrive during it (see ``ReconcileCursor``). A batch that
came back full with lane room to spare continues immediately; a full lane stops,
and each completion nudges its own definition again, so a backfill flows
without ever filling the engine with the whole library.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import and_, case, func, literal_column, or_, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import SelectOfScalar

from app.core.config import settings
from app.core.logging import get_logger
from app.core.time import ensure_utc, utcnow
from app.db.affected import affected
from app.db.models import (
    ACTIVE_JOB_STATES,
    Job,
    JobKind,
    JobState,
    ReconcileCursor,
    WorkFence,
)
from app.db.session import get_session_factory
from app.db.transactions import begin_write

from . import catalog as catalog_module
from . import executors, fences
from .contracts import (
    ActiveExecution,
    Deduplicated,
    DiscoveryBudget,
    DuringAdditions,
    EngineEvidence,
    EngineStatus,
    ExecutionKind,
    JobDefinition,
    JobOutcome,
    LaneOrder,
    PrioritizedWorkSource,
    SkipReason,
    StepRunner,
    SubmitOutcome,
    WorkItem,
    WorkPriority,
)
from .jobs import TERMINAL_STATES, ActiveJobExists, active_job_predicate, jobs
from .sources import ScheduleSource
from .submission import (
    execution_id,
    hand_over,
    nudge,
    prepare_submission,
    queue_pass,
    submit,
)

logger = get_logger(__name__)
_TERMINAL_RECOVERY_BATCH = 500

_MAX_LOOPS = 20
_LANE_WAIT_LIMIT_S = 30
_SQLITE_RECENT_FINISH_LIMIT = 64
_DISCOVERY_PREFIX = "discovery:"


class Verdict(StrEnum):
    NONE = "none"
    SUBMIT = "submit"
    INTERRUPT = "interrupt"
    FAIL = "fail"
    COMPLETE = "complete"


class Reason(StrEnum):
    """Why ``decide`` reached its verdict; it lands on an interrupted or failed Job."""

    INTERRUPTED_REPEATEDLY = "interrupted_repeatedly"
    RESUBMIT = "resubmit"
    FIRST_ATTEMPT = "first_attempt"
    RETRY_PENDING = "retry_pending"
    SUBMISSION_IN_FLIGHT = "submission_in_flight"
    EXECUTION_LOST = "execution_lost"
    TERMINAL_WRITE_LOST = "terminal_write_lost"
    ENGINE_FAILED = "engine_failed"
    EXECUTION_CANCELLED = "execution_cancelled"
    APPLICATION_UPGRADED = "application_upgraded"
    EXECUTOR_LOST = "executor_lost"
    IN_PROGRESS = "in_progress"


class PassNote(StrEnum):
    """What a pass observed besides a verdict, counted for its log line."""

    LANE_FULL = "lane_full"
    COOLING_DOWN = "cooling_down"
    ALREADY_ACTIVE = "already_active"
    CLAIMED_ELSEWHERE = "claimed_elsewhere"
    WAITING_FOR_ADDITIONS = "waiting_for_additions"
    YIELDING_TO_INTERACTIVE = "yielding_to_interactive"


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    reason: Reason
    cancel_engine: bool = False


def decide(
    job: Job,
    evidence: EngineEvidence | None,
    *,
    now: datetime,
    app_version: str,
    live_executors: frozenset[str],
    max_resubmits: int,
    grace: timedelta,
) -> Decision:
    """The pure decision table for one non-terminal Job.

    ``evidence`` is what the engine recorded about the Job's current attempt,
    ``None`` when it has no record of it. ``live_executors`` are the executors
    proven alive; a running execution held by any other is stranded. Every
    branch names why.
    """
    if job.state is JobState.INTERRUPTED:
        if job.resubmits > max_resubmits:
            return Decision(Verdict.FAIL, Reason.INTERRUPTED_REPEATEDLY)
        return Decision(Verdict.SUBMIT, Reason.RESUBMIT)
    if job.attempts == 0:
        return Decision(Verdict.SUBMIT, Reason.FIRST_ATTEMPT)
    if job.submitted_epoch != job.execution_epoch:
        return Decision(Verdict.SUBMIT, Reason.RETRY_PENDING)
    if evidence is None:
        if now - ensure_utc(job.updated_at) < grace:
            return Decision(Verdict.NONE, Reason.SUBMISSION_IN_FLIGHT)
        return Decision(Verdict.INTERRUPT, Reason.EXECUTION_LOST)
    status = evidence.status
    if status is EngineStatus.SUCCEEDED:
        return Decision(Verdict.COMPLETE, Reason.TERMINAL_WRITE_LOST)
    if status is EngineStatus.FAILED:
        return Decision(Verdict.FAIL, Reason.ENGINE_FAILED)
    if status is EngineStatus.CANCELLED:
        return Decision(Verdict.INTERRUPT, Reason.EXECUTION_CANCELLED)
    if evidence.app_version is not None and evidence.app_version != app_version:
        return Decision(
            Verdict.INTERRUPT, Reason.APPLICATION_UPGRADED, cancel_engine=True
        )
    if (
        status is EngineStatus.RUNNING
        and evidence.executor_id is not None
        and evidence.executor_id not in live_executors
    ):
        return Decision(Verdict.INTERRUPT, Reason.EXECUTOR_LOST, cancel_engine=True)
    return Decision(Verdict.NONE, Reason.IN_PROGRESS)


@dataclass
class PassResult:
    """What one look over a definition did, and whether it has to look again.

    ``paced`` looks again after a pause. So does ``waiting_for_lane``, when other
    definitions' Jobs fill the lane, but behind the passes already queued: one of
    them may be what frees it (``_look_after_lane_wait``). ``adopted`` looks again
    at once: the engine held an attempt its Job had not recorded, and its executor
    may have died.
    """

    submitted: int = 0
    deferred: int = 0
    interrupted: int = 0
    failed: int = 0
    completed: int = 0
    skipped: int = 0
    full: bool = False
    # Discovery needs to look again after a pause.
    paced: bool = False
    waiting_for_lane: bool = False
    adopted: bool = False
    # The earliest moment a subject held back by the resubmit cooldown is due.
    cooling_until: datetime | None = None
    outcomes: dict[str, int] = field(default_factory=dict)

    def count(self, outcome: Reason | PassNote | SkipReason) -> None:
        self.outcomes[outcome] = self.outcomes.get(outcome, 0) + 1


def _live_executors(
    *, now: datetime | None = None, session: Session | None = None
) -> frozenset[str]:
    """Executors proven alive: every heartbeating one, and this process's engine."""
    own = catalog_module.get_engine().executor_id
    return frozenset(executors.live_ids(now=now, session=session) | {own})


@dataclass(frozen=True)
class EngineSnapshot:
    """What the engine is running and who is alive, read once per sweep round."""

    active: list[ActiveExecution]
    live: frozenset[str]


def engine_snapshot(*, now: datetime | None = None) -> EngineSnapshot:
    live = _live_executors(now=now)
    return EngineSnapshot(catalog_module.get_engine().active(), live)


def _stranded(executor_id: str | None, live: frozenset[str]) -> bool:
    """Whether an execution's engine owner is not proven alive."""
    return executor_id is not None and executor_id not in live


def _interrupt(job: Job, reason: Reason, *, now: datetime) -> bool:
    from app.core.metrics import record_resubmit

    with get_session_factory().scoped_session() as session:
        row = jobs.lock_execution(
            session,
            job.id,
            epoch=job.execution_epoch,
            attempt=job.attempts,
            states=(job.state,),
        )
        if row is None or row.state not in ACTIVE_JOB_STATES:
            return False
        row.state = JobState.INTERRUPTED
        row.resubmits += 1
        row.updated_at = now
        session.add(row)
        session.commit()
    jobs.update(
        job.id,
        expected_attempt=job.attempts,
        expected_epoch=job.execution_epoch,
        error=reason,
        retryable=True,
    )
    record_resubmit(job.kind)
    return True


def _repair(definition: JobDefinition, *, now: datetime, result: PassResult) -> None:
    engine = catalog_module.get_engine()
    with get_session_factory().scoped_session() as session:
        refused = definition.admission(session)
        ordering = (
            [
                case((col(Job.state) != JobState.RUNNING, 0), else_=1),
                col(Job.updated_at),
                col(Job.id),
            ]
            if refused is not None
            else [col(Job.updated_at), col(Job.id)]
        )
        rows = list(
            session.exec(
                select(Job)
                .where(Job.kind == definition.name, active_job_predicate())
                .order_by(*ordering)
                .limit(settings.jobs_reconcile_batch)
            ).all()
        )
        for row in rows:
            session.expunge(row)
        live = _live_executors(now=now, session=session) if rows else frozenset()
    if not rows:
        return
    admission = _RecoveryAdmission(definition)
    lane = catalog_module.get_catalog().lanes[definition.lane]
    if lane.queue_order is LaneOrder.FIFO:
        owner = admission.load()
        if owner is not None and all(row.id != owner for row in rows):
            # The ordinary update-order page may hide its creation-order owner.
            # Add at most that one own-definition Job: the bound is batch + 1.
            with get_session_factory().scoped_session() as session:
                recovery = session.exec(
                    select(Job)
                    .where(
                        col(Job.id) == owner,
                        col(Job.kind) == definition.name,
                        active_job_predicate(),
                    )
                    .limit(1)
                ).first()
                if recovery is not None:
                    session.expunge(recovery)
                    rows.append(recovery)
    ids = [
        execution_id(row.id, row.attempts, row.execution_epoch)
        for row in rows
        if row.attempts > 0
    ]
    evidence = engine.evidence(ids) if ids else {}
    grace = timedelta(seconds=settings.jobs_submit_grace_seconds)
    for row in rows:
        seen = (
            evidence.get(execution_id(row.id, row.attempts, row.execution_epoch))
            if row.attempts
            else None
        )
        decision = decide(
            row,
            seen,
            now=now,
            app_version=settings.app_version,
            live_executors=live,
            max_resubmits=settings.jobs_max_resubmits,
            grace=grace,
        )
        if refused is not None and decision.verdict is not Verdict.COMPLETE:
            # Only a healthy execution already running may finish. An execution
            # lost to a crash or upgrade is a new processing attempt.
            healthy = (
                row.state is JobState.RUNNING
                and seen is not None
                and seen.status is EngineStatus.RUNNING
                and decision.reason is Reason.IN_PROGRESS
            )
            if healthy:
                # Rotate checked healthy attempts behind older lost attempts.
                # A full batch of long producers must not hide the lost backlog.
                with get_session_factory().scoped_session() as session:
                    session.execute(
                        update(Job)
                        .where(
                            col(Job.id) == row.id,
                            col(Job.state) == JobState.RUNNING,
                            col(Job.execution_epoch) == row.execution_epoch,
                            col(Job.attempts) == row.attempts,
                        )
                        .values(updated_at=utcnow())
                    )
                    session.commit()
                continue
            if row.attempts and seen is not None:
                try:
                    engine.cancel(
                        execution_id(row.id, row.attempts, row.execution_epoch)
                    )
                except Exception:  # noqa: BLE001 - admission blocks execution; next pass retries cancellation
                    logger.warning("engine cancel failed", extra={"job_id": row.id})
                    result.deferred += 1
                    continue
            settled = jobs.settle_attempt(
                row.id,
                row.attempts,
                JobOutcome.CANCELLED,
                error=refused,
                execution_epoch=row.execution_epoch,
                expected_state=row.state,
                on_failure=definition.on_failure,
            )
            if settled is None:
                result.deferred += 1
                continue
            admission.settled(row.id)
            result.skipped += 1
            result.count(refused)
            result.full = len(rows) >= settings.jobs_reconcile_batch
            continue
        result.count(decision.reason)
        if decision.verdict is Verdict.NONE:
            continue
        if decision.verdict in (
            Verdict.SUBMIT,
            Verdict.INTERRUPT,
        ) and not admission.allows(row):
            # Legacy queued intent stays durable without spending retry attempts
            # or occupying every FIFO execution slot ahead of interactive work.
            result.deferred += 1
            result.count(PassNote.LANE_FULL)
            continue
        if decision.cancel_engine and row.attempts:
            try:
                engine.cancel(execution_id(row.id, row.attempts, row.execution_epoch))
            except Exception:  # noqa: BLE001 - the next pass retries the cancel
                logger.warning("engine cancel failed", extra={"job_id": row.id})
                result.deferred += 1
                continue
        if decision.verdict is Verdict.COMPLETE:
            settled = jobs.settle_attempt(
                row.id,
                row.attempts,
                JobOutcome.COMPLETED,
                execution_epoch=row.execution_epoch,
                expected_state=row.state,
                on_failure=definition.on_failure,
            )
            if settled is None:
                result.deferred += 1
                continue
            admission.settled(row.id)
            result.completed += 1
            continue
        if decision.verdict is Verdict.FAIL:
            settled = jobs.settle_attempt(
                row.id,
                row.attempts,
                JobOutcome.FAILED,
                error=decision.reason,
                execution_epoch=row.execution_epoch,
                expected_state=row.state,
                on_failure=definition.on_failure,
            )
            if settled is None:
                result.deferred += 1
                continue
            admission.settled(row.id)
            result.failed += 1
            continue
        if decision.verdict is Verdict.INTERRUPT:
            if not _interrupt(row, decision.reason, now=now):
                result.deferred += 1
                continue
            result.interrupted += 1
            with get_session_factory().scoped_session() as session:
                fresh = session.get(Job, row.id)
                exhausted = (
                    fresh is not None
                    and fresh.execution_epoch == row.execution_epoch
                    and fresh.attempts == row.attempts
                    and fresh.state is JobState.INTERRUPTED
                    and fresh.resubmits > settings.jobs_max_resubmits
                )
            if exhausted:
                assert fresh is not None
                settled = jobs.settle_attempt(
                    fresh.id,
                    fresh.attempts,
                    JobOutcome.FAILED,
                    error=Reason.INTERRUPTED_REPEATEDLY,
                    execution_epoch=fresh.execution_epoch,
                    expected_state=fresh.state,
                    on_failure=definition.on_failure,
                )
                if settled is not None:
                    admission.settled(fresh.id)
                result.failed += 1
                continue
        submit_job(row.id, result)


@dataclass
class _RecoveryAdmission:
    """One lazy owner lookup per batch, including a cached empty result."""

    definition: JobDefinition
    loaded: bool = field(default=False, init=False)
    owner: str | None = field(default=None, init=False)

    def allows(self, row: Job) -> bool:
        lane = catalog_module.get_catalog().lanes[self.definition.lane]
        if (
            row.priority is not WorkPriority.BACKFILL
            or lane.queue_order is not LaneOrder.FIFO
        ):
            return True
        return self.load() == row.id

    def load(self) -> str | None:
        if not self.loaded:
            self.owner = _recovery_owner(self.definition)
            self.loaded = True
        return self.owner

    def settled(self, job_id: str) -> None:
        if self.loaded and self.owner == job_id:
            self.owner = None
            self.loaded = False


def _backfill_owner_select(definition: JobDefinition) -> SelectOfScalar[str]:
    """The same bounded owner selection governs observation and reservation."""
    catalog = catalog_module.get_catalog()
    definitions = [
        item.name
        for item in catalog.definitions.values()
        if item.lane == definition.lane
    ]
    admitted = or_(
        col(Job.backfill_admission_epoch) == col(Job.execution_epoch),
        and_(
            col(Job.attempts) > 0, col(Job.submitted_epoch) == col(Job.execution_epoch)
        ),
    )
    return (
        select(Job.id)
        .where(
            col(Job.kind).in_(definitions),
            col(Job.priority) == WorkPriority.BACKFILL,
            active_job_predicate(),
        )
        .order_by(
            case((col(Job.state) == JobState.RUNNING, 0), (admitted, 1), else_=2),
            col(Job.created_at),
            col(Job.id),
        )
        .limit(1)
    )


def _recovery_owner(definition: JobDefinition) -> str | None:
    with get_session_factory().scoped_session() as session:
        return session.exec(_backfill_owner_select(definition)).first()


def _reserve_backfill_epoch(
    job_id: str, definition: JobDefinition, lease: _DiscoveryLease, result: PassResult
) -> str | None:
    """Commit current-epoch admission before engine I/O, under live lane authority."""
    with get_session_factory().scoped_session() as session:
        begin_write(session, immediate=True)
        if not _renew_discovery_lease(session, lease):
            result.count(PassNote.CLAIMED_ELSEWHERE)
            return None
        row = session.get(Job, job_id)
        if row is None or row.state not in ACTIVE_JOB_STATES:
            return None
        epoch = row.execution_epoch
        owner = _backfill_owner_select(definition).correlate(None).scalar_subquery()
        claimed = affected(
            session,
            update(Job)
            .where(
                col(Job.id) == job_id,
                col(Job.kind) == definition.name,
                col(Job.execution_epoch) == epoch,
                col(Job.priority) == WorkPriority.BACKFILL,
                active_job_predicate(),
                col(Job.id) == owner,
            )
            .values(backfill_admission_epoch=epoch)
            .execution_options(synchronize_session=False),
        )
        if not claimed:
            result.count(PassNote.LANE_FULL)
            return None
        session.commit()
        return epoch


def submit_job(
    job_id: str,
    result: PassResult,
    *,
    lease: _DiscoveryLease | None = None,
    expedite: bool = False,
) -> None:
    """Submit one active Job's next attempt under the lane's admission rules.

    The one path by which a Job reaches the engine, whether a pass found it or
    the request that recorded it dispatches it directly: backfill on a FIFO
    lane reserves its epoch first, and every outcome is counted in ``result``.
    """
    owned: _DiscoveryLease | None = None
    try:
        with get_session_factory().scoped_session() as session:
            row = session.get(Job, job_id)
            if row is None or row.state not in ACTIVE_JOB_STATES:
                return
            definition = catalog_module.get_catalog().definition(row.kind)
            lane = catalog_module.get_catalog().lanes[definition.lane]
            reserve = (
                row.priority is WorkPriority.BACKFILL
                and lane.queue_order is LaneOrder.FIFO
            )
            # Nothing happens between this read and the submission unless an
            # epoch must be reserved first, so the read serves both.
            prepared = (
                None if reserve else prepare_submission(session, row, expedite=expedite)
            )
        if reserve:
            if lease is None:
                candidate = _new_discovery_lease(definition)
                fences.acquire(
                    candidate.name,
                    holder=candidate.holder,
                    reason="backfill submission",
                )
                owned = candidate
                lease = candidate
            epoch = _reserve_backfill_epoch(job_id, definition, lease, result)
            if epoch is None:
                result.deferred += 1
                return
            outcome = submit(job_id, reserved_backfill_epoch=epoch)
        else:
            outcome = None if prepared is None else hand_over(prepared)
    except fences.FenceHeld:
        result.count(PassNote.CLAIMED_ELSEWHERE)
        result.deferred += 1
        return
    except Exception:  # noqa: BLE001 - committed admission retains intent across an ACK crash
        logger.exception("job submission failed", extra={"job_id": job_id})
        result.deferred += 1
        return
    finally:
        if owned is not None:
            fences.release(owned.name, holder=owned.holder)
    if outcome is None:
        return
    if outcome is SubmitOutcome.DEDUPLICATED:
        result.deferred += 1
    else:
        result.submitted += 1
        result.adopted |= outcome is SubmitOutcome.EXISTING


def _headroom(definition: JobDefinition) -> int:
    catalog = catalog_module.get_catalog()
    lane = catalog.lanes[definition.lane]
    depth = catalog_module.get_engine().lane_depth(lane.name)
    return max(0, lane.headroom - depth.queued)


def _discovery_budget(session: Session, definition: JobDefinition) -> DiscoveryBudget:
    catalog = catalog_module.get_catalog()
    lane = catalog.lanes[definition.lane]
    definitions = [
        item.name
        for item in catalog.definitions.values()
        if item.lane == definition.lane
    ]
    lane_jobs = col(Job.kind).in_(definitions)
    if not definition.batch_interactive_discovery:
        # Buffered covers and plates may already occupy several waves. Leave
        # prompt sources (such as an opened viewer) their own shared queue
        # allowance, while still sharing the single backfill slot.
        batched = [
            name
            for name in definitions
            if catalog.definition(name).batch_interactive_discovery
        ]
        if batched:
            lane_jobs = and_(
                lane_jobs,
                or_(
                    col(Job.kind).not_in(batched),
                    col(Job.priority) == WorkPriority.BACKFILL,
                ),
            )
    counts = dict(
        session.exec(
            select(Job.priority, func.count(col(Job.id)))
            .where(
                lane_jobs,
                active_job_predicate(),
                or_(
                    col(Job.priority) == WorkPriority.BACKFILL,
                    col(Job.state).in_([JobState.QUEUED, JobState.INTERRUPTED]),
                ),
            )
            .group_by(col(Job.priority))
        ).all()
    )
    # Batched sources fill three waves. The first claim that leaves one
    # wave queued wakes discovery while that reserve can still feed the lane.
    target = lane.concurrency * (3 if definition.batch_interactive_discovery else 1)
    interactive = max(0, target - counts.get(WorkPriority.INTERACTIVE, 0))
    backfill = max(0, 1 - counts.get(WorkPriority.BACKFILL, 0))
    return DiscoveryBudget(
        total=min(settings.jobs_reconcile_batch, interactive + backfill),
        interactive=interactive,
        backfill=backfill,
    )


def _discover(definition: JobDefinition, *, now: datetime, result: PassResult) -> None:
    source = definition.source
    if source is None:
        return
    with get_session_factory().scoped_session() as session:
        if definition.admission(session) is not None:
            return
        during = definition.during_additions
        if during is not DuringAdditions.RUNS and jobs.any_active(
            session, catalog_module.get_catalog().additions
        ):
            if during is DuringAdditions.WAITS:
                # The last addition to settle nudges this definition.
                result.count(PassNote.WAITING_FOR_ADDITIONS)
                return
            result.paced = True
        catalog = catalog_module.get_catalog()
        if any(
            catalog.interactive_waiting(session, name, now=now)
            for name in definition.yields_to
        ):
            result.count(PassNote.YIELDING_TO_INTERACTIVE)
            return
        if isinstance(source, PrioritizedWorkSource):
            budget = _discovery_budget(session, definition)
            limit = budget.total
            if limit <= 0:
                result.count(PassNote.LANE_FULL)
                return
            items: Sequence[WorkItem] = source.pending_prioritized(
                session, now=now, budget=budget
            )
        else:
            limit = min(settings.jobs_reconcile_batch, _headroom(definition))
            if limit <= 0:
                result.count(PassNote.LANE_FULL)
                # A Job of this definition wakes it on completion. Other
                # definitions' Jobs wake only themselves, so a lane they fill
                # would leave this source to the tick, minutes later.
                if not jobs.any_active(session, (definition.name,)):
                    result.waiting_for_lane = True
                return
            items = source.pending(session, now=now, limit=limit)
        finished = (
            {}
            if definition.drain
            else _recently_finished(
                session,
                definition.name,
                [item.subject_key for item in items],
                now=now,
            )
        )
    lease: _DiscoveryLease | None = None
    if isinstance(source, PrioritizedWorkSource) and items:
        lease = _new_discovery_lease(definition)
        try:
            fences.acquire(lease.name, holder=lease.holder, reason="priority discovery")
        except fences.FenceHeld:
            result.count(PassNote.CLAIMED_ELSEWHERE)
            # The other holder discovers its own source. Its release does not
            # wake this source, whose pending items still need a Job.
            result.paced = True
            return
    try:
        cooldown = timedelta(seconds=settings.jobs_resubmit_cooldown_seconds)
        eligible = []
        for item in items:
            last = finished.get(item.subject_key)
            if last is not None:
                due = last + cooldown
                result.deferred += 1
                result.count(PassNote.COOLING_DOWN)
                if result.cooling_until is None or due < result.cooling_until:
                    result.cooling_until = due
                continue
            eligible.append(item)
        created = _create_and_submit_all(
            definition, eligible, now=now, result=result, lease=lease
        )
        # A full batch continues straight away only when it made progress. The same
        # subjects would come straight back if it did not: ones held back by the
        # cooldown, or ones whose Jobs are still queued (the source is ahead of the
        # engine, and those Jobs' completions nudge the next pass).
        result.full = (
            len(items) >= limit and created > 0 and result.cooling_until is None
        )
    finally:
        if lease is not None:
            fences.release(lease.name, holder=lease.holder)


def _recently_finished(
    session: Session, definition: JobKind, subject_keys: list[str], *, now: datetime
) -> dict[str, datetime]:
    """Subjects of ``subject_keys`` whose Jobs of ``definition`` already
    finished ``jobs_resubmit_burst`` times within the cooldown window, with
    when the latest one finished."""
    window = settings.jobs_resubmit_cooldown_seconds
    if not subject_keys or window <= 0:
        return {}
    since = now - timedelta(seconds=window)
    in_window = col(Job.finished_at) > since
    if session.get_bind().dialect.name == "sqlite":
        overflow = session.exec(
            select(Job.finished_at)
            .where(in_window)
            .offset(_SQLITE_RECENT_FINISH_LIMIT)
            .limit(1)
        ).first()
        if overflow is None:
            in_window = func.likelihood(in_window, literal_column("0.000001"))
    rows = session.exec(
        select(Job.subject_key, func.max(Job.finished_at), func.count(col(Job.id)))
        .where(
            col(Job.kind) == definition,
            col(Job.subject_key).in_(subject_keys),
            col(Job.state).in_(TERMINAL_STATES),
            in_window,
            ~col(Job.status_json).contains(SkipReason.DERIVATIVE_GROUP_DISABLED.value),
        )
        .group_by(col(Job.subject_key))
    ).all()
    burst = settings.jobs_resubmit_burst
    return {
        subject: ensure_utc(at)
        for subject, at, count in rows
        if at is not None and count >= burst
    }


@dataclass(frozen=True)
class _DiscoveryLease:
    name: str
    holder: str


def _lease_owner(executor_id: str) -> str:
    """An executor as a lease names it; the column also has to fit the pass."""
    return executor_id[:95]


def _new_discovery_lease(definition: JobDefinition) -> _DiscoveryLease:
    """One pass's claim on its lane, naming the process that would release it."""
    return _DiscoveryLease(
        name=f"{_DISCOVERY_PREFIX}{definition.lane.value}",
        holder=f"{_lease_owner(executors.executor_id())}:{uuid.uuid4().hex}",
    )


def _renew_discovery_lease(session: Session, lease: _DiscoveryLease) -> bool:
    """The successful conditional write locks admission authority until commit."""
    now = utcnow()
    return bool(
        affected(
            session,
            update(WorkFence)
            .where(
                col(WorkFence.name) == lease.name,
                col(WorkFence.holder) == lease.holder,
                col(WorkFence.expires_at) > now,
            )
            .values(
                heartbeat_at=now,
                expires_at=now + timedelta(seconds=settings.fence_ttl_seconds),
            ),
        )
    )


def _create_and_submit_all(
    definition: JobDefinition,
    items: Sequence[WorkItem],
    *,
    now: datetime,
    result: PassResult,
    lease: _DiscoveryLease | None = None,
) -> int:
    """Create the items' Jobs in one write transaction, then submit each.

    One writer acquisition per batch instead of one per item: under ingest
    load each SQLite ``BEGIN IMMEDIATE`` waited ~60 ms behind mesh
    publication. The lease is renewed and the lane budget read once, and the
    budget is then spent locally, since every Job created here is QUEUED.
    Returns how many Jobs were created.
    """
    if not items:
        return 0
    created: list[tuple[WorkItem, str]] = []
    latest_occurrence: datetime | None = None
    with get_session_factory().scoped_session() as session:
        room: dict[WorkPriority, int] | None = None
        # Explicitly begun, and immediately: sqlite3's legacy mode would make
        # each SAVEPOINT below its own outer transaction, committed at release,
        # and a deferred snapshot taken by the reads could not upgrade to write.
        begin_write(session, immediate=True)
        if lease is not None:
            if not _renew_discovery_lease(session, lease):
                for _item in items:
                    result.count(PassNote.CLAIMED_ELSEWHERE)
                return 0
            budget = _discovery_budget(session, definition)
            room = {
                WorkPriority.INTERACTIVE: budget.interactive,
                WorkPriority.BACKFILL: budget.backfill,
            }
        for item in items:
            if room is not None and room[item.priority] == 0:
                result.count(PassNote.LANE_FULL)
                continue
            # Domain-owned hooks decide admission; coordinator knows no settings.
            if definition.admission(session) is not None:
                continue
            try:
                # A savepoint keeps one subject's conflict from undoing the
                # batch (PostgreSQL can race the unique index; SQLite holds the
                # writer and is refused by the active-Job check instead).
                with session.begin_nested():
                    job_id = jobs.create(
                        definition=definition.name,
                        subject_key=item.subject_key,
                        owner_user_id=item.owner_user_id,
                        priority=item.priority,
                        session=session,
                    )
            except ActiveJobExists, IntegrityError:
                result.count(PassNote.ALREADY_ACTIVE)
                continue
            if room is not None:
                room[item.priority] -= 1
            if item.occurrence_at is not None and (
                latest_occurrence is None
                or ensure_utc(latest_occurrence) < ensure_utc(item.occurrence_at)
            ):
                latest_occurrence = item.occurrence_at
            created.append((item, job_id))
        if latest_occurrence is not None:
            _record_occurrence(session, definition.name, latest_occurrence)
        session.commit()
    for item, job_id in created:
        if item.skip is not None:
            jobs.finish(job_id, JobOutcome.CANCELLED, error=item.skip)
            result.skipped += 1
            result.count(item.skip)
            continue
        submit_job(job_id, result, lease=lease)
    return len(created)


def _record_occurrence(session: Session, source: JobKind, occurrence: datetime) -> None:
    cursor = session.get(ReconcileCursor, source) or ReconcileCursor(source=source)
    if cursor.last_occurrence_at is None or ensure_utc(
        cursor.last_occurrence_at
    ) < ensure_utc(occurrence):
        cursor.last_occurrence_at = occurrence
    session.add(cursor)


def _claim(
    source: JobKind, holder: str, *, now: datetime, scheduled: bool = False
) -> bool:
    ttl = timedelta(seconds=max(settings.fence_ttl_seconds, 60))
    with get_session_factory().scoped_session() as session:
        if session.get(ReconcileCursor, source) is None:
            session.add(ReconcileCursor(source=source))
            session.commit()
        claimed = affected(
            session,
            update(ReconcileCursor)
            .where(
                col(ReconcileCursor.source) == source,
                or_(
                    col(ReconcileCursor.holder).is_(None),
                    col(ReconcileCursor.holder_expires_at) < now,
                ),
            )
            .values(
                holder=holder,
                holder_expires_at=now + ttl,
                pass_queued_at=None,
                pass_priority=None,
                last_pass_started_at=now,
            ),
        )
        if not claimed:
            if scheduled:
                # Delayed alarms carry no dirty stamp until they fire. The
                # owner may already have looked just before this occurrence
                # became due. Make its release repeat discovery in that case.
                session.execute(
                    update(ReconcileCursor)
                    .where(
                        col(ReconcileCursor.source) == source,
                        or_(
                            col(ReconcileCursor.nudged_at).is_(None),
                            col(ReconcileCursor.nudged_at) < now,
                        ),
                    )
                    .values(nudged_at=now)
                )
            # This queued execution has reached the owner and lost single-flight.
            # Its marker must stop covering later nudges once it returns. Keep
            # newer queued stamps and the live holder unchanged.
            session.execute(
                update(ReconcileCursor)
                .where(
                    col(ReconcileCursor.source) == source,
                    col(ReconcileCursor.pass_queued_at) <= now,
                )
                .values(pass_queued_at=None, pass_priority=None)
            )
        session.commit()
    return bool(claimed)


def _release(
    source: JobKind, holder: str, *, started: datetime, result: PassResult
) -> bool:
    """Release the claim unless a nudge arrived after ``started``."""
    now = utcnow()
    with get_session_factory().scoped_session() as session:
        released = affected(
            session,
            update(ReconcileCursor)
            .where(
                col(ReconcileCursor.source) == source,
                col(ReconcileCursor.holder) == holder,
                or_(
                    col(ReconcileCursor.nudged_at).is_(None),
                    col(ReconcileCursor.nudged_at) <= started,
                ),
            )
            .values(
                holder=None,
                holder_expires_at=None,
                last_pass_finished_at=now,
                last_pass_submitted=result.submitted,
                last_pass_deferred=result.deferred,
            ),
        )
        if not released:
            ttl = timedelta(seconds=max(settings.fence_ttl_seconds, 60))
            session.execute(
                update(ReconcileCursor)
                .where(
                    col(ReconcileCursor.source) == source,
                    col(ReconcileCursor.holder) == holder,
                )
                .values(holder_expires_at=now + ttl, last_pass_started_at=now)
            )
        session.commit()
    return bool(released)


def _force_release(source: JobKind, holder: str) -> None:
    with get_session_factory().scoped_session() as session:
        session.execute(
            update(ReconcileCursor)
            .where(
                col(ReconcileCursor.source) == source,
                col(ReconcileCursor.holder) == holder,
            )
            .values(holder=None, holder_expires_at=None, last_pass_finished_at=utcnow())
        )
        session.commit()


def run_pass(source: JobKind, *, holder: str | None = None) -> PassResult:
    """One claimed, bounded, self-continuing pass over one definition."""
    from app.core.metrics import record_reconcile_pass

    definition = catalog_module.get_catalog().definition(source)
    holder = holder or executors.executor_id()
    total = PassResult()
    started_clock = time.monotonic()
    now = utcnow()
    if not _claim(
        source, holder, now=now, scheduled=isinstance(definition.source, ScheduleSource)
    ):
        total.count(PassNote.CLAIMED_ELSEWHERE)
        return total
    try:
        for _ in range(_MAX_LOOPS):
            started = now
            result = PassResult()
            _repair(definition, now=now, result=result)
            _discover(definition, now=now, result=result)
            _merge(total, result)
            if result.full or result.adopted:
                now = utcnow()
                continue
            if _release(source, holder, started=started, result=result):
                break
            now = utcnow()
        else:
            _force_release(source, holder)
            nudge(source)
    except Exception:
        _force_release(source, holder)
        raise
    _schedule_next(definition, also=total.cooling_until)
    if total.paced:
        queue_pass(source, delay=settings.jobs_paced_discovery_seconds)
    elif total.waiting_for_lane:
        _look_after_lane_wait(source, now=utcnow())
    record_reconcile_pass(
        source,
        time.monotonic() - started_clock,
        {
            "submitted": total.submitted,
            "deferred": total.deferred,
            "interrupted": total.interrupted,
            "failed": total.failed,
            "completed": total.completed,
            "skipped": total.skipped,
        },
    )
    return total


def _look_after_lane_wait(source: JobKind, *, now: datetime) -> None:
    """Look again soon behind every queued pass, and within a bound ahead of them.

    The soon look waits its turn, because a queued pass may be what frees the
    lane. On its own it could wait for ever: passes that keep arriving are all
    interactive. So one interactive look is due within ``_LANE_WAIT_LIMIT_S``.

    Every look asks for both again, so each is one execution per slot of time:
    however often a source is asked, its looks neither multiply nor go ahead of
    the others more than once per half limit. A slot is never the one a running
    look was asked in, which would make the engine refuse its successor.
    """
    pace = settings.jobs_paced_discovery_seconds
    instant = now.timestamp()
    queue_pass(
        source,
        delay=pace,
        priority=WorkPriority.BACKFILL,
        routing=Deduplicated(f"reconcile:{source.value}:lane-look:{instant // pace}"),
    )
    slot = _LANE_WAIT_LIMIT_S // 2
    due = (int(instant) // slot + 2) * slot
    queue_pass(
        source,
        delay=due - instant,
        routing=Deduplicated(f"reconcile:{source.value}:lane-wait:{due}"),
    )


def _merge(total: PassResult, result: PassResult) -> None:
    total.submitted += result.submitted
    total.deferred += result.deferred
    total.interrupted += result.interrupted
    total.failed += result.failed
    total.completed += result.completed
    total.skipped += result.skipped
    total.full = result.full
    total.paced = total.paced or result.paced
    total.waiting_for_lane = total.waiting_for_lane or result.waiting_for_lane
    if result.cooling_until is not None and (
        total.cooling_until is None or result.cooling_until < total.cooling_until
    ):
        total.cooling_until = result.cooling_until
    for key, value in result.outcomes.items():
        total.outcomes[key] = total.outcomes.get(key, 0) + value


def _schedule_next(definition: JobDefinition, *, also: datetime | None = None) -> None:
    """Ask for a delayed pass at the source's next due time, if it has one.

    ``also`` is a due time the pass itself found (a subject cooling down); the
    earlier of the two wins.
    """
    if definition.source is None:
        return
    now = utcnow()
    with get_session_factory().scoped_session() as session:
        due = definition.source.next_due(session, now=now)
    if also is not None and (due is None or ensure_utc(also) < ensure_utc(due)):
        due = also
    if due is None:
        return
    delay = (ensure_utc(due) - now).total_seconds()
    if 0 < delay <= settings.jobs_reconcile_interval_seconds:
        # The source can wait for storage while it looks up the alarm.
        # Enqueue a relative delay only for the time that is still left.
        now = utcnow()
        remaining = (ensure_utc(due) - now).total_seconds()
        nudge(definition.name, now=now, delay=remaining if remaining > 0 else None)


def execute_pass(source: JobKind, runner: StepRunner) -> None:
    """Engine entry point for one reconcile execution."""
    from .contracts import NO_RETRY

    runner.run("work.reconcile", lambda: _pass_summary(source), NO_RETRY)


def _pass_summary(source: JobKind) -> int:
    return run_pass(source).submitted


def sweep_lost_passes(
    *, now: datetime | None = None, snapshot: EngineSnapshot | None = None
) -> int:
    """Cancel reconcile passes a dead executor was running.

    Passes are not Jobs, so repair never interrupts them, and their lane is
    global: each one a killed or stopped process left running holds a slot
    everywhere until it is cancelled. A pass is idempotent and every source is
    nudged again (at startup, and by each tick), so cancelling one loses nothing.
    ``snapshot`` is the round's shared read; without one it is read here.
    """
    if snapshot is None:
        snapshot = engine_snapshot(now=now)
    live = snapshot.live
    engine = catalog_module.get_engine()
    cancelled = 0
    for execution in snapshot.active:
        if (
            execution.kind is not ExecutionKind.PASS
            or execution.status is not EngineStatus.RUNNING
            or not _stranded(execution.executor_id, live)
        ):
            continue
        try:
            engine.cancel(execution.execution_id)
            cancelled += 1
        except Exception:  # noqa: BLE001 - the next sweep retries
            logger.warning(
                "lost pass cancel failed", extra={"id": execution.execution_id}
            )
    return cancelled


def release_lost_claims(*, live: frozenset[str]) -> int:
    """Free the sources and lanes whose pass died with its executor.

    Only its holder releases a claim. Left to expire, a dead one turns away the
    startup pass that would rerun the interrupted work, and nothing asks again
    until a later tick. Returns how many sources were freed.
    """
    fences.release_lost(
        _DISCOVERY_PREFIX,
        owners={_lease_owner(owner) for owner in live | {executors.executor_id()}},
    )
    with get_session_factory().scoped_session() as session:
        released = affected(
            session,
            update(ReconcileCursor)
            .where(
                col(ReconcileCursor.holder).is_not(None),
                col(ReconcileCursor.holder).not_in(live | {executors.executor_id()}),
            )
            .values(holder=None, holder_expires_at=None),
        )
        session.commit()
    return released


def sweep_lost_terminal_attempts(
    *, now: datetime | None = None, snapshot: EngineSnapshot | None = None
) -> int:
    """Free engine slots that a settled Job's execution still holds.

    A Job can commit its outcome just before the engine records workflow
    success, and normal repair only sees active Jobs. Two such executions are
    cancelled in the engine without changing the Job's durable result:

    - one whose executor is lost: nothing will ever end it;
    - one still running a stale window after its Job settled. A cancelled
      Job's execution is left to stop on its own, because cancelling it in the
      engine frees its lane slot while its step still runs; a step that never
      checks for withdrawal would otherwise hold that slot until a restart.
    """
    now = now or utcnow()
    overdue_before = now - timedelta(seconds=settings.jobs_executor_stale_seconds)
    if snapshot is None:
        snapshot = engine_snapshot(now=now)
    live = snapshot.live
    engine = catalog_module.get_engine()
    candidates = [
        execution
        for execution in snapshot.active
        if execution.kind is ExecutionKind.JOB
        and execution.status is EngineStatus.RUNNING
    ]
    cancelled = 0
    # Bound every IN query while examining the entire candidate set. Missing
    # or superseded attempts in an early batch cannot hide a later owner.
    batch_size = min(settings.jobs_reconcile_batch, _TERMINAL_RECOVERY_BATCH)
    for offset in range(0, len(candidates), batch_size):
        batch = candidates[offset : offset + batch_size]
        identifiers = {execution.execution_id.partition(":")[0] for execution in batch}
        with get_session_factory().scoped_session() as session:
            terminal = session.exec(
                select(Job.id, Job.attempts, Job.execution_epoch, Job.updated_at).where(
                    col(Job.id).in_(identifiers), col(Job.state).in_(TERMINAL_STATES)
                )
            ).all()
            # A terminal write is a Job's last; its time is when it settled.
            overdue = {
                execution_id(job_id, attempt, epoch): ensure_utc(settled)
                <= overdue_before
                for job_id, attempt, epoch, settled in terminal
            }
        targets = [
            execution
            for execution in batch
            if execution.execution_id in overdue
            and (
                overdue[execution.execution_id]
                or _stranded(execution.executor_id, live)
            )
        ]
        if not targets:
            continue
        # Engine calls own no caller SQL transaction. A restarted executor may
        # have registered or recovered this workflow since the first snapshot.
        evidence = engine.evidence([execution.execution_id for execution in targets])
        still_live = _live_executors(now=now)
        for execution in targets:
            seen = evidence.get(execution.execution_id)
            if (
                seen is None
                or seen.status is not EngineStatus.RUNNING
                or seen.executor_id != execution.executor_id
                or not (
                    overdue[execution.execution_id]
                    or _stranded(seen.executor_id, still_live)
                )
            ):
                continue
            try:
                engine.cancel(execution.execution_id)
                cancelled += 1
            except Exception:  # noqa: BLE001 - the periodic sweep retries
                logger.warning(
                    "lost terminal attempt cancel failed",
                    extra={"id": execution.execution_id},
                )
    return cancelled


def sweep_lost_work(*, now: datetime | None = None) -> tuple[int, int]:
    """Every lost-work sweep over one read of the engine and the executors.

    Returns how many passes and how many settled Jobs' executions were
    cancelled.
    """
    snapshot = engine_snapshot(now=now)
    release_lost_claims(live=snapshot.live)
    passes = sweep_lost_passes(now=now, snapshot=snapshot)
    if passes:
        logger.warning("cancelled %d reconcile pass(es) of a lost executor", passes)
    terminal = sweep_lost_terminal_attempts(now=now, snapshot=snapshot)
    if terminal:
        logger.warning("freed %d slot(s) held by settled Jobs' executions", terminal)
    return passes, terminal


def tick() -> None:
    """Free lost passes and terminal attempt wrappers, then nudge every source."""
    from .submission import nudge_all

    sweep_lost_work()
    nudge_all()


def sweep_foreign_versions() -> int:
    """Cancel executions another application version left behind.

    Their Jobs stay active; the next pass sees the cancellation (or the version
    mismatch) and resubmits them on this version's code.
    """
    engine = catalog_module.get_engine()
    cancelled = 0
    for execution in engine.foreign_version_executions():
        try:
            engine.cancel(execution)
            cancelled += 1
        except Exception:  # noqa: BLE001 - the repair pass settles the rest
            logger.warning("foreign version cancel failed", extra={"id": execution})
    return cancelled


__all__ = [
    "Decision",
    "PassResult",
    "Verdict",
    "decide",
    "execute_pass",
    "release_lost_claims",
    "run_pass",
    "sweep_foreign_versions",
    "sweep_lost_passes",
    "sweep_lost_terminal_attempts",
    "sweep_lost_work",
    "tick",
]
