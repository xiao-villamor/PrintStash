"""A reconcile pass against the real database: repair, discover, and bound.

``decide`` (unit-tested) says what a Job needs; this file defends what a pass
*does* about it, on real rows and a real engine: submitting first attempts,
interrupting and resubmitting lost ones, failing exhausted ones and calling
their failure hook, finishing ones whose terminal write was lost. Discovery
creates one Job per pending subject, never more than the batch or the lane's
headroom allows, and holds back a subject that keeps coming straight back.

A pass is single-flight per definition, re-runs itself when a nudge lands
while it runs, and asks for a delayed pass at its source's next due time.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone

import pytest
from sqlmodel import Session, select

from app.core.config import _overlay, settings
from app.core.time import utcnow
from app.db.models import (
    Job,
    JobKind,
    JobState,
    LaneName,
    ReconcileCursor,
    WorkPriority,
)
from app.modules.work import catalog as catalog_module
from app.modules.work import executors, fences
from app.modules.work import reconciler as reconciler_module
from app.modules.work.catalog import WorkCatalog, default_lanes
from app.modules.work.contracts import (
    Deduplicated,
    EngineStatus,
    JobDefinition,
    JobSubmission,
    Lane,
    PassSubmission,
    SkipReason,
    Step,
    WorkItem,
)
from app.modules.work.reconciler import (
    run_pass,
    sweep_foreign_versions,
    sweep_lost_passes,
)
from app.modules.work.submission import execution_id, nudge, queue_pass
from app.runtime.engine.inline import InlineJobEngine

# Probe definitions borrow real kinds and a real lane: the catalog each test
# binds holds only these two, so nothing else answers to those names.
REQUESTED = JobKind.INGESTION_UPLOAD
SOURCED = JobKind.SOURCES_SCAN
PROBE_LANE = LaneName.MAINTENANCE


@dataclass
class Probe:
    items: list[WorkItem] = field(default_factory=list)
    due: datetime | None = None
    calls: int = 0
    failures: list[tuple[str, str]] = field(default_factory=list)
    on_pending: object | None = None


PROBE = Probe()


class _Source:
    def pending(self, session, *, now, limit):
        PROBE.calls += 1
        if callable(PROBE.on_pending):
            PROBE.on_pending()
        return PROBE.items[:limit]

    def next_due(self, session, *, now):
        return PROBE.due


def _noop(_ctx) -> None:
    return None


def _failed(_session, subject: str, reason: str) -> None:
    PROBE.failures.append((subject, reason))


@pytest.fixture
def engine() -> InlineJobEngine:
    PROBE.items = []
    PROBE.due = None
    PROBE.calls = 0
    PROBE.failures = []
    PROBE.on_pending = None
    lanes = {**default_lanes(), PROBE_LANE: Lane(PROBE_LANE, 1)}
    catalog = WorkCatalog(
        [
            JobDefinition(
                name=REQUESTED,
                lane=PROBE_LANE,
                steps=(Step(f"{REQUESTED}.run", _noop),),
                label="Requested probe",
                on_failure=_failed,
            ),
            JobDefinition(
                name=SOURCED,
                lane=PROBE_LANE,
                steps=(Step(f"{SOURCED}.run", _noop),),
                label="Sourced probe",
                source=_Source(),
            ),
        ],
        lanes=lanes,
    )
    built = InlineJobEngine(catalog)
    built.launch(listen_lanes=None)
    catalog_module.bind(built, catalog)
    return built


def _definition(kind: JobKind):
    return catalog_module.get_catalog().definition(kind)


def _undecided(*_args, **_kwargs):
    return reconciler_module.Decision(
        reconciler_module.Verdict.NONE, reconciler_module.Reason.IN_PROGRESS
    )


def _row(session: Session, job_id: str) -> Job:
    session.expire_all()
    row = session.get(Job, job_id)
    assert row is not None
    return row


def _jobs(session: Session, kind: JobKind = SOURCED) -> list[Job]:
    session.expire_all()
    return list(session.exec(select(Job).where(Job.kind == kind)).all())


def _items(*subjects: str, **kw) -> list[WorkItem]:
    return [WorkItem(subject_key=subject, **kw) for subject in subjects]


def _passes(engine: InlineJobEngine, source: JobKind) -> list:
    return [
        execution
        for execution in engine.executions.values()
        if isinstance(execution.submission, PassSubmission)
        and execution.submission.source == source
    ]


def _stale(make_job, *, attempts: int = 1, **kw) -> Job:
    """A running Job last touched past the submission grace."""
    return make_job(
        kind=REQUESTED,
        state=kw.pop("state", JobState.RUNNING),
        attempts=attempts,
        updated_at=utcnow() - timedelta(seconds=settings.jobs_submit_grace_seconds + 5),
        **kw,
    )


class TestRepair:
    def test_submitting_a_job_is_one_read_before_the_recording_write(
        self,
        engine: InlineJobEngine,
        make_job,
        db_session: Session,
        transactions: list[str],
    ) -> None:
        job = make_job(kind=REQUESTED)
        result = reconciler_module.PassResult()
        transactions.clear()

        reconciler_module.submit_job(job.id, result)

        assert (result.submitted, _row(db_session, job.id).attempts) == (1, 1)
        assert len(transactions) == 2

    def test_a_pass_over_request_work_with_no_jobs_is_one_read(
        self, engine: InlineJobEngine, transactions: list[str]
    ) -> None:
        result = reconciler_module.PassResult()
        transactions.clear()

        reconciler_module._repair(_definition(REQUESTED), now=utcnow(), result=result)
        reconciler_module._discover(_definition(REQUESTED), now=utcnow(), result=result)

        assert len(transactions) == 1

    def test_repair_reads_stale_executors_with_its_jobs(
        self, engine: InlineJobEngine, make_job, transactions: list[str], monkeypatch
    ) -> None:
        make_job(kind=REQUESTED, state=JobState.RUNNING, attempts=1)
        monkeypatch.setattr(engine, "evidence", lambda _ids: {})
        monkeypatch.setattr(reconciler_module, "decide", _undecided)
        transactions.clear()

        reconciler_module._repair(
            _definition(REQUESTED), now=utcnow(), result=reconciler_module.PassResult()
        )

        assert len(transactions) == 1

    def test_a_bounded_repair_takes_tied_jobs_in_id_order(
        self,
        engine: InlineJobEngine,
        make_job,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setitem(_overlay, "jobs_reconcile_batch", 2)
        engine.catalog.lanes[PROBE_LANE] = Lane(PROBE_LANE, 10)
        tied = utcnow() - timedelta(minutes=1)
        for job_id in ("job-tie-c", "job-tie-a", "job-tie-b"):
            make_job(kind=REQUESTED, id=job_id, updated_at=tied)

        reconciler_module._repair(
            _definition(REQUESTED), now=utcnow(), result=reconciler_module.PassResult()
        )

        attempts = {
            job_id: _row(db_session, job_id).attempts
            for job_id in ("job-tie-a", "job-tie-b", "job-tie-c")
        }
        assert attempts == {"job-tie-a": 1, "job-tie-b": 1, "job-tie-c": 0}

    def test_submits_the_first_attempt_of_a_queued_job(
        self, engine: InlineJobEngine, make_job, db_session: Session
    ) -> None:
        job = make_job(kind=REQUESTED)

        result = run_pass(REQUESTED)

        assert result.submitted == 1
        assert _row(db_session, job.id).attempts == 1
        assert execution_id(job.id, 1, job.execution_epoch) in engine.executions

    def test_resubmits_an_execution_the_engine_lost(
        self, engine: InlineJobEngine, make_job, db_session: Session
    ) -> None:
        job = _stale(make_job)

        result = run_pass(REQUESTED)

        row = _row(db_session, job.id)
        assert (result.interrupted, result.submitted) == (1, 1)
        assert (row.attempts, row.resubmits) == (2, 1)
        assert execution_id(job.id, 2, job.execution_epoch) in engine.executions

    def test_records_why_a_job_was_interrupted(
        self, engine: InlineJobEngine, make_job, db_session: Session
    ) -> None:
        import json

        job = _stale(make_job)

        run_pass(REQUESTED)

        assert json.loads(_row(db_session, job.id).status_json)["error"] == (
            "execution_lost"
        )

    def test_fails_a_job_lost_more_often_than_its_budget(
        self, engine: InlineJobEngine, make_job, db_session: Session
    ) -> None:
        job = _stale(make_job, resubmits=settings.jobs_max_resubmits)

        result = run_pass(REQUESTED)

        assert result.failed == 1
        assert _row(db_session, job.id).state == JobState.FAILED
        # The definition withdraws the subject so the source stops offering it.
        assert PROBE.failures == [(job.subject_key, "interrupted_repeatedly")]

    def test_finishes_a_job_whose_terminal_write_was_lost(
        self, engine: InlineJobEngine, make_job, db_session: Session
    ) -> None:
        job = _stale(make_job)
        run_pass(REQUESTED)
        engine.executions[
            execution_id(job.id, 2, job.execution_epoch)
        ].status = EngineStatus.SUCCEEDED

        result = run_pass(REQUESTED)

        assert result.completed == 1
        assert _row(db_session, job.id).state == JobState.COMPLETED

    def test_fails_a_job_the_engine_failed(
        self, engine: InlineJobEngine, make_job, db_session: Session
    ) -> None:
        job = make_job(kind=REQUESTED)
        run_pass(REQUESTED)
        engine.executions[
            execution_id(job.id, 1, job.execution_epoch)
        ].status = EngineStatus.FAILED

        result = run_pass(REQUESTED)

        assert result.failed == 1
        assert _row(db_session, job.id).state == JobState.FAILED
        assert PROBE.failures == [(job.subject_key, "engine_failed")]

    def test_reruns_work_stranded_on_a_dead_executor(
        self, engine: InlineJobEngine, make_job, make_work_executor, db_session
    ) -> None:
        dead = make_work_executor("dead-executor", stale=True)
        job = make_job(kind=REQUESTED)
        run_pass(REQUESTED)
        stranded = engine.executions[execution_id(job.id, 1, job.execution_epoch)]
        stranded.status = EngineStatus.RUNNING
        stranded.executor_id = dead.executor_id

        result = run_pass(REQUESTED)

        assert result.interrupted == 1
        assert stranded.status is EngineStatus.CANCELLED
        assert _row(db_session, job.id).attempts == 2

    def test_reruns_work_whose_executor_left_no_record(
        self, engine: InlineJobEngine, make_job, db_session
    ) -> None:
        # A clean stop deletes its row even when the engine's shutdown wait
        # left a step running; the engine never recovers another id's work.
        job = make_job(kind=REQUESTED)
        run_pass(REQUESTED)
        stranded = engine.executions[execution_id(job.id, 1, job.execution_epoch)]
        stranded.status = EngineStatus.RUNNING
        stranded.executor_id = "stopped-executor"

        result = run_pass(REQUESTED)

        assert result.interrupted == 1
        assert _row(db_session, job.id).attempts == 2

    def test_leaves_work_of_this_processs_engine_alone(
        self, engine: InlineJobEngine, make_job, db_session
    ) -> None:
        # This process's engine is running the pass, so it is alive whether or
        # not its row is written yet.
        job = make_job(kind=REQUESTED)
        run_pass(REQUESTED)
        running = engine.executions[execution_id(job.id, 1, job.execution_epoch)]
        running.status = EngineStatus.RUNNING
        running.executor_id = engine.executor_id

        result = run_pass(REQUESTED)

        assert result.interrupted == 0
        assert running.status is EngineStatus.RUNNING

    def test_reruns_work_of_another_version(
        self, engine: InlineJobEngine, make_job, db_session: Session
    ) -> None:
        job = make_job(kind=REQUESTED)
        run_pass(REQUESTED)
        old = engine.executions[execution_id(job.id, 1, job.execution_epoch)]
        old.app_version = "0.0.1-previous"

        run_pass(REQUESTED)

        assert old.status is EngineStatus.CANCELLED
        assert _row(db_session, job.id).attempts == 2

    def test_an_engine_that_cannot_cancel_leaves_the_job_for_the_next_pass(
        self, engine: InlineJobEngine, make_job, db_session: Session, monkeypatch
    ) -> None:
        job = make_job(kind=REQUESTED)
        run_pass(REQUESTED)
        engine.executions[
            execution_id(job.id, 1, job.execution_epoch)
        ].app_version = "0.0.1-previous"

        def unreachable(_execution_id):
            raise RuntimeError("engine down")

        monkeypatch.setattr(engine, "cancel", unreachable)

        result = run_pass(REQUESTED)

        assert result.deferred == 1
        row = _row(db_session, job.id)
        assert (row.state, row.attempts) == (JobState.QUEUED, 1)

    def test_leaves_live_work_alone(
        self, engine: InlineJobEngine, make_job, db_session: Session
    ) -> None:
        job = make_job(kind=REQUESTED)
        run_pass(REQUESTED)

        result = run_pass(REQUESTED)

        assert (result.submitted, result.interrupted) == (0, 0)
        assert result.outcomes.get("in_progress") == 1
        assert _row(db_session, job.id).attempts == 1


class TestDiscover:
    def test_submits_one_job_per_pending_subject(
        self, engine: InlineJobEngine, db_session: Session
    ) -> None:
        PROBE.items = _items("a", "b")

        result = run_pass(SOURCED)

        assert result.submitted == 2
        assert sorted(job.subject_key for job in _jobs(db_session)) == ["a", "b"]

    def test_the_job_takes_what_its_item_asked_for(
        self, engine: InlineJobEngine, db_session: Session, make_user
    ) -> None:
        owner = make_user()
        PROBE.items = _items(
            "mine", priority=WorkPriority.INTERACTIVE, owner_user_id=owner.id
        )

        run_pass(SOURCED)

        (job,) = _jobs(db_session)
        assert (job.priority, job.owner_user_id) == (WorkPriority.INTERACTIVE, owner.id)

    def test_a_subject_with_an_active_job_gets_no_second_one(
        self, engine: InlineJobEngine, db_session: Session, make_job
    ) -> None:
        make_job(kind=SOURCED, subject="busy", state=JobState.RUNNING, attempts=1)
        PROBE.items = _items("busy")

        result = run_pass(SOURCED)

        assert result.outcomes.get("already_active") == 1
        assert len(_jobs(db_session)) == 1

    def test_never_offers_more_than_the_lanes_headroom(
        self, engine: InlineJobEngine, db_session: Session
    ) -> None:
        # One slot, headroom factor 2: a backfill never floods the engine.
        headroom = engine.catalog.lanes[PROBE_LANE].headroom
        PROBE.items = _items(*[f"s{n}" for n in range(headroom + 3)])

        run_pass(SOURCED)

        assert len(_jobs(db_session)) == headroom

    def test_a_full_lane_offers_nothing(
        self, engine: InlineJobEngine, db_session: Session
    ) -> None:
        PROBE.items = _items(*[f"s{n}" for n in range(10)])
        run_pass(SOURCED)
        PROBE.calls = 0

        result = run_pass(SOURCED)

        assert result.outcomes.get("lane_full") == 1
        assert PROBE.calls == 0

    def test_a_full_batch_with_room_left_continues_in_the_same_pass(
        self, engine: InlineJobEngine, db_session: Session
    ) -> None:
        _overlay["jobs_reconcile_batch"] = 2
        engine.catalog.lanes[PROBE_LANE] = Lane(PROBE_LANE, 10)
        subjects = [f"s{n}" for n in range(5)]
        remaining = list(subjects)

        def drain_as_created():
            created = {job.subject_key for job in _jobs(db_session)}
            PROBE.items = _items(*[s for s in remaining if s not in created])

        PROBE.on_pending = drain_as_created

        result = run_pass(SOURCED)

        assert result.submitted == 5
        assert sorted(job.subject_key for job in _jobs(db_session)) == subjects

    def test_a_batch_of_subjects_already_in_flight_does_not_spin(
        self, engine: InlineJobEngine, db_session: Session, make_job
    ) -> None:
        # Regression: a source reporting subjects whose Jobs are still queued
        # filled the batch every loop, so the pass looped to its limit and then
        # nudged itself again, forever.
        _overlay["jobs_reconcile_batch"] = 2
        engine.catalog.lanes[PROBE_LANE] = Lane(PROBE_LANE, 10)
        for subject in ("a", "b"):
            make_job(kind=SOURCED, subject=subject)
        PROBE.items = _items("a", "b")

        result = run_pass(SOURCED)

        assert PROBE.calls == 1
        assert result.outcomes.get("already_active") == 2

    def test_creates_a_batch_in_one_writer_transaction(
        self, engine: InlineJobEngine, db_session: Session, monkeypatch
    ) -> None:
        # Each BEGIN IMMEDIATE waited ~60 ms behind mesh publication under load.
        writes = []
        begin = reconciler_module.begin_write

        def counted(session, *, immediate=False):
            writes.append(immediate)
            begin(session, immediate=immediate)

        monkeypatch.setattr(reconciler_module, "begin_write", counted)
        # The probe lane (concurrency 1, FIFO) has room for two pending Jobs.
        PROBE.items = _items("a", "b")

        result = run_pass(SOURCED)

        assert sorted(job.subject_key for job in _jobs(db_session)) == ["a", "b"]
        assert writes == [True]
        assert result.submitted == 2

    def test_one_active_subject_does_not_undo_the_rest_of_its_batch(
        self, engine: InlineJobEngine, db_session: Session, make_job
    ) -> None:
        # Running, so it holds no pending slot of the two the probe lane has.
        make_job(kind=SOURCED, subject="a", state=JobState.RUNNING, attempts=1)
        PROBE.items = _items("a", "b")

        # One discovery: a full batch that made progress makes run_pass look
        # again, and that second look finds both subjects active.
        result = reconciler_module.PassResult()
        reconciler_module._discover(_definition(SOURCED), now=utcnow(), result=result)

        assert sorted(job.subject_key for job in _jobs(db_session)) == ["a", "b"]
        assert result.outcomes.get("already_active") == 1
        assert result.submitted == 1

    def test_records_the_latest_occurrence_of_a_batch(
        self, engine: InlineJobEngine, db_session: Session
    ) -> None:
        later = utcnow().replace(microsecond=0)
        earlier = later - timedelta(minutes=5)
        PROBE.items = [
            WorkItem(subject_key="sched@2", occurrence_at=later),
            WorkItem(subject_key="sched@1", occurrence_at=earlier),
        ]

        run_pass(SOURCED)

        db_session.expire_all()
        cursor = db_session.get(ReconcileCursor, SOURCED)
        assert cursor is not None and cursor.last_occurrence_at is not None
        assert cursor.last_occurrence_at.replace(tzinfo=None) == later.replace(
            tzinfo=None
        )

    def test_records_a_declined_occurrence_as_a_cancelled_job(
        self, engine: InlineJobEngine, db_session: Session
    ) -> None:
        # A skip is a verdict, not an absence: the admin page shows it.
        occurrence = utcnow().replace(microsecond=0)
        PROBE.items = _items(
            "sched@1",
            skip=SkipReason.PREVIOUS_STILL_RUNNING,
            occurrence_at=occurrence,
        )

        result = run_pass(SOURCED)

        (job,) = _jobs(db_session)
        assert result.skipped == 1
        assert job.state == JobState.CANCELLED
        cursor = db_session.get(ReconcileCursor, SOURCED)
        assert cursor is not None and cursor.last_occurrence_at is not None

    def test_holds_back_a_subject_that_keeps_coming_straight_back(
        self, engine: InlineJobEngine, db_session: Session, make_job
    ) -> None:
        # Finished work the source still reports would otherwise spin: the
        # burst allowance runs it again a few times, then waits it out.
        for _ in range(settings.jobs_resubmit_burst):
            make_job(kind=SOURCED, subject="loop", state=JobState.COMPLETED)
        PROBE.items = _items("loop")

        result = run_pass(SOURCED)

        assert result.outcomes.get("cooling_down") == 1
        assert result.cooling_until is not None
        assert len(_jobs(db_session)) == settings.jobs_resubmit_burst
        assert any(ex.status is EngineStatus.DELAYED for ex in _passes(engine, SOURCED))

    def test_a_drain_is_never_held_back_for_finishing_often(
        self, engine: InlineJobEngine, db_session: Session, make_job
    ) -> None:
        # A drain's one subject comes back whenever new work arrives (every
        # upload projects the library again); holding it back stalled search.
        from dataclasses import replace

        drained = replace(engine.catalog.definitions[SOURCED], drain=True)
        engine.catalog.definitions[SOURCED] = drained
        for _ in range(settings.jobs_resubmit_burst):
            make_job(kind=SOURCED, subject="drain", state=JobState.COMPLETED)
        PROBE.items = _items("drain")

        result = run_pass(SOURCED)

        assert result.submitted == 1
        assert "cooling_down" not in result.outcomes

    def test_a_subject_finished_fewer_times_than_the_burst_runs_again(
        self, engine: InlineJobEngine, db_session: Session, make_job
    ) -> None:
        make_job(kind=SOURCED, subject="again", state=JobState.COMPLETED)
        PROBE.items = _items("again")

        result = run_pass(SOURCED)

        assert result.submitted == 1


class TestPass:
    @staticmethod
    def _consume_discovered_work(engine: InlineJobEngine) -> None:
        from dataclasses import replace

        def consume(_ctx):
            PROBE.items.clear()

        engine.catalog.definitions[SOURCED] = replace(
            engine.catalog.definitions[SOURCED],
            steps=(Step(f"{SOURCED}.consume", consume),),
        )

    def test_a_pass_already_claimed_elsewhere_does_nothing(
        self, engine: InlineJobEngine, db_session: Session
    ) -> None:
        db_session.add(
            ReconcileCursor(
                source=SOURCED,
                holder="another-executor",
                holder_expires_at=utcnow() + timedelta(minutes=1),
            )
        )
        db_session.commit()
        PROBE.items = _items("a")

        result = run_pass(SOURCED)

        assert result.outcomes == {"claimed_elsewhere": 1}
        assert _jobs(db_session) == []

    def test_an_expired_claim_is_taken_over(
        self, engine: InlineJobEngine, db_session: Session
    ) -> None:
        db_session.add(
            ReconcileCursor(
                source=SOURCED,
                holder="dead-executor",
                holder_expires_at=utcnow() - timedelta(seconds=1),
            )
        )
        db_session.commit()
        PROBE.items = _items("a")

        assert run_pass(SOURCED).submitted == 1

    def test_releases_its_claim(self, engine: InlineJobEngine, db_session) -> None:
        run_pass(SOURCED)

        db_session.expire_all()
        cursor = db_session.get(ReconcileCursor, SOURCED)
        assert cursor is not None
        assert (cursor.holder, cursor.last_pass_finished_at is not None) == (None, True)

    def test_a_nudge_during_a_pass_runs_it_again(
        self, engine: InlineJobEngine, db_session: Session
    ) -> None:
        # The dirty mark: work recorded while the pass was already past its
        # discovery must not wait for the next tick.
        def nudge_once():
            if PROBE.calls == 1:
                PROBE.items = _items("late")
                nudge(SOURCED)

        PROBE.on_pending = nudge_once

        run_pass(SOURCED)

        assert PROBE.calls == 2
        assert [job.subject_key for job in _jobs(db_session)] == ["late"]
        assert _passes(engine, SOURCED) == []

    def test_due_alarm_while_discovery_releases_its_claim_keeps_the_occurrence(
        self, engine: InlineJobEngine, db_session: Session, monkeypatch
    ) -> None:
        from app.modules.work.sources import ScheduleSource, fixed

        clock = utcnow().replace(second=3, microsecond=0)
        cadence = fixed("* * * * * */5")
        engine.catalog.definitions[SOURCED] = replace(
            _definition(SOURCED),
            source=ScheduleSource(SOURCED, cadence, settlement_cron=cadence),
        )
        db_session.add(
            ReconcileCursor(
                source=SOURCED, last_occurrence_at=clock - timedelta(seconds=3)
            )
        )
        db_session.commit()
        monkeypatch.setattr(reconciler_module, "utcnow", lambda: clock)
        nudge(SOURCED, now=clock, delay=2)
        (alarm,) = _passes(engine, SOURCED)
        release = reconciler_module._release

        def deliver_after_discovery(*args, **kwargs):
            nonlocal clock
            if alarm.status is EngineStatus.DELAYED:
                # The owner saw no work before the deadline. Deliver the
                # alarm while that pass still holds the single-flight claim.
                clock += timedelta(seconds=2)
                engine.advance(2)
                assert engine.run_one() is alarm
            return release(*args, **kwargs)

        monkeypatch.setattr(reconciler_module, "_release", deliver_after_discovery)
        run_pass(SOURCED, holder="owner")

        assert alarm.status is EngineStatus.SUCCEEDED
        assert [j.subject_key for j in _jobs(db_session)] == [
            f"{SOURCED.value}@{clock.isoformat()}"
        ]
        cursor = db_session.get(ReconcileCursor, SOURCED)
        assert cursor is not None and cursor.holder is None

    def test_overlapping_loser_does_not_cover_the_next_nudge(
        self, engine: InlineJobEngine, db_session: Session
    ) -> None:
        from app.modules.work.reconciler import PassNote

        losers = []

        def overlap_once():
            if PROBE.calls == 1:
                nudge(SOURCED)
                # Execute the queued pass while the original still owns its
                # claim. This is the actual durable-engine interleaving.
                losers.append(run_pass(SOURCED, holder="competing-executor"))
                engine.drain()

        PROBE.on_pending = overlap_once
        run_pass(SOURCED, holder="original-executor")

        assert losers[0].outcomes == {PassNote.CLAIMED_ELSEWHERE: 1}
        assert PROBE.calls == 2
        assert all(
            ex.status is EngineStatus.SUCCEEDED for ex in _passes(engine, SOURCED)
        )
        db_session.expire_all()
        cursor = db_session.get(ReconcileCursor, SOURCED)
        assert cursor is not None and cursor.holder is None
        assert cursor.pass_queued_at is None
        assert cursor.pass_priority is None

        PROBE.on_pending = None
        self._consume_discovered_work(engine)
        PROBE.items = _items("next-upload")
        before = len(_passes(engine, SOURCED))
        nudge(SOURCED)
        assert len(_passes(engine, SOURCED)) == before + 1
        engine.drain()
        assert [job.subject_key for job in _jobs(db_session)] == ["next-upload"]

    @pytest.mark.parametrize(
        ("holder", "stamp_delta", "cleared"),
        [("original", -1, True), ("original", 1, False), ("replacement", -1, True)],
    )
    def test_losing_claim_acknowledges_only_its_elapsed_queue_stamp(
        self, engine, db_session, holder, stamp_delta, cleared
    ):
        from app.modules.work.reconciler import _claim

        run_pass(SOURCED)
        db_session.expire_all()
        cursor = db_session.get(ReconcileCursor, SOURCED)
        assert cursor is not None
        invocation = utcnow()
        queued = invocation + timedelta(seconds=stamp_delta)
        expiry = invocation + timedelta(minutes=1)
        cursor.holder = holder
        cursor.holder_expires_at = expiry
        cursor.nudged_at = queued
        cursor.pass_queued_at = queued
        cursor.pass_priority = WorkPriority.INTERACTIVE
        db_session.add(cursor)
        db_session.commit()

        assert _claim(SOURCED, "competing-executor", now=invocation) is False

        db_session.expire_all()
        cursor = db_session.get(ReconcileCursor, SOURCED)
        assert cursor is not None
        assert cursor.pass_queued_at == (
            None if cleared else queued.replace(tzinfo=None)
        )
        assert cursor.pass_priority == (None if cleared else WorkPriority.INTERACTIVE)
        assert cursor.holder == holder
        assert cursor.holder_expires_at == expiry.replace(tzinfo=None)
        assert cursor.nudged_at == queued.replace(tzinfo=None)

    def test_bounded_handoff_queues_after_competing_passes_have_finished(
        self, engine: InlineJobEngine, db_session: Session
    ) -> None:
        def overlap_every_iteration():
            nudge(SOURCED)
            engine.drain()

        PROBE.on_pending = overlap_every_iteration
        run_pass(SOURCED, holder="original-executor")

        assert PROBE.calls == 20
        pending = [
            ex for ex in _passes(engine, SOURCED) if ex.status is EngineStatus.QUEUED
        ]
        assert len(pending) == 1
        assert all(
            ex.status in {EngineStatus.SUCCEEDED, EngineStatus.QUEUED}
            for ex in _passes(engine, SOURCED)
        )
        PROBE.on_pending = None
        self._consume_discovered_work(engine)
        PROBE.items = _items("handoff-upload")
        engine.drain()
        assert [job.subject_key for job in _jobs(db_session)] == ["handoff-upload"]

    def test_a_pass_that_never_settles_hands_over(
        self, engine: InlineJobEngine, db_session: Session
    ) -> None:
        PROBE.on_pending = lambda: nudge(SOURCED)

        run_pass(SOURCED)

        assert PROBE.calls == 20
        db_session.expire_all()
        cursor = db_session.get(ReconcileCursor, SOURCED)
        assert cursor is not None and cursor.holder is None

    def test_asks_for_a_pass_at_the_sources_next_due_time(
        self, engine: InlineJobEngine
    ) -> None:
        PROBE.due = utcnow() + timedelta(seconds=90)

        run_pass(SOURCED)

        (delayed,) = [
            ex for ex in _passes(engine, SOURCED) if ex.status is EngineStatus.DELAYED
        ]
        assert 80 < (delayed.submission.delay_seconds or 0) <= 90

    @pytest.mark.parametrize(
        ("elapsed_ms", "remaining"),
        [(700, 1.3), (2_000, None), (2_300, None)],
    )
    def test_a_slow_read_does_not_postpone_discovery(
        self, engine, monkeypatch, elapsed_ms, remaining
    ):
        clock = utcnow()
        due = clock + timedelta(seconds=2)

        def read_due(_self, _session, *, now):
            nonlocal clock
            clock += timedelta(milliseconds=elapsed_ms)
            return due

        monkeypatch.setattr(reconciler_module, "utcnow", lambda: clock)
        monkeypatch.setattr(_Source, "next_due", read_due)

        run_pass(SOURCED)

        (alarm,) = _passes(engine, SOURCED)
        assert alarm.submission.delay_seconds == remaining
        expected = EngineStatus.DELAYED if remaining else EngineStatus.QUEUED
        assert alarm.status is expected

    def test_a_lane_full_of_other_work_looks_again_once_it_drains(
        self, engine: InlineJobEngine, make_job, db_session: Session
    ) -> None:
        # The other definition's completions wake only that definition, so
        # waiting for them would leave this source to the tick.
        self._consume_discovered_work(engine)
        for _ in range(engine.catalog.lanes[PROBE_LANE].headroom):
            make_job(kind=REQUESTED)
        run_pass(REQUESTED)
        PROBE.items = _items("a")
        assert run_pass(SOURCED).outcomes.get("lane_full") == 1

        engine.drain()
        engine.advance(settings.jobs_paced_discovery_seconds)
        engine.drain()

        assert [job.subject_key for job in _jobs(db_session)] == ["a"]

    def test_a_wait_for_a_full_lane_lets_the_pass_that_frees_it_run(
        self, engine: InlineJobEngine, make_job
    ) -> None:
        """A killed process leaves its Jobs holding the lane.

        Every source that is due there looks again every couple of seconds; were
        those looks ahead of the startup sweep, its pass over the dead work never ran.
        """
        for _ in range(engine.catalog.lanes[PROBE_LANE].headroom):
            make_job(kind=REQUESTED)
        run_pass(REQUESTED)
        engine.launch(listen_lanes=[LaneName.RECONCILE])
        PROBE.items = _items("a")
        assert run_pass(SOURCED).outcomes.get("lane_full") == 1

        engine.advance(settings.jobs_paced_discovery_seconds)
        nudge(REQUESTED, priority=WorkPriority.BACKFILL)
        for _ in range(5):
            engine.run_one()
            engine.advance(settings.jobs_paced_discovery_seconds)

        assert [ex.status for ex in _passes(engine, REQUESTED)] == [
            EngineStatus.SUCCEEDED
        ]

    def test_a_wait_for_a_full_lane_is_bounded_under_a_constant_flow(
        self, engine: InlineJobEngine, make_job, db_session: Session
    ) -> None:
        for _ in range(engine.catalog.lanes[PROBE_LANE].headroom):
            make_job(kind=REQUESTED)
        run_pass(REQUESTED)
        engine.launch(listen_lanes=[LaneName.RECONCILE])
        PROBE.items = _items("a")
        assert run_pass(SOURCED).outcomes.get("lane_full") == 1
        for execution in engine.executions.values():
            if execution.submission.lane == PROBE_LANE:
                execution.status = EngineStatus.SUCCEEDED

        for _ in range(35):
            queue_pass(REQUESTED)
            queue_pass(REQUESTED)
            engine.run_one()
            engine.advance(1)

        assert [job.subject_key for job in _jobs(db_session)] == ["a"]

    def test_a_long_wait_goes_ahead_once_per_slot(
        self, engine: InlineJobEngine, make_job, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A dozen waiting sources must not fill the lane with their own looks."""
        slot = datetime.fromtimestamp(utcnow().timestamp() // 15 * 15, tz=timezone.utc)
        for _ in range(engine.catalog.lanes[PROBE_LANE].headroom):
            make_job(kind=REQUESTED)
        run_pass(REQUESTED)
        PROBE.items = _items("a")

        for second in (0, 5, 14, 15):
            now = slot + timedelta(seconds=second)
            monkeypatch.setattr(reconciler_module, "utcnow", lambda now=now: now)
            assert run_pass(SOURCED).outcomes.get("lane_full") == 1

        ahead = [
            execution.submission.delay_seconds
            for execution in _passes(engine, SOURCED)
            if execution.submission.priority is WorkPriority.INTERACTIVE
        ]
        assert ahead == [30, 30]

    def test_a_wait_for_a_full_lane_keeps_one_pace_however_long_it_lasts(
        self, engine: InlineJobEngine, make_job, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        start = utcnow() - timedelta(seconds=engine.clock)
        monkeypatch.setattr(
            reconciler_module,
            "utcnow",
            lambda: start + timedelta(seconds=engine.clock),
        )
        for _ in range(engine.catalog.lanes[PROBE_LANE].headroom):
            make_job(kind=REQUESTED)
        run_pass(REQUESTED)
        engine.launch(listen_lanes=[LaneName.RECONCILE])
        PROBE.items = _items("a")
        run_pass(SOURCED)

        looks = []
        for _ in range(120):
            engine.advance(1)
            while (look := engine.run_one()) is not None:
                looks.append(look.submission.source)

        assert set(looks) == {SOURCED}
        paced = 120 / settings.jobs_paced_discovery_seconds
        assert paced / 2 <= len(looks) <= paced + 120 / 15

    def test_a_lane_full_of_its_own_work_waits_for_that_work(
        self, engine: InlineJobEngine
    ) -> None:
        # Each of its own Jobs wakes it on completion; a timed retry on top
        # would be a pass every few seconds for as long as the lane is full.
        PROBE.items = _items(*[f"s{n}" for n in range(10)])
        run_pass(SOURCED)

        assert run_pass(SOURCED).outcomes.get("lane_full") == 1
        assert not [
            ex for ex in _passes(engine, SOURCED) if ex.status is EngineStatus.DELAYED
        ]

    def test_a_due_time_beyond_the_tick_is_left_to_the_tick(
        self, engine: InlineJobEngine
    ) -> None:
        PROBE.due = utcnow() + timedelta(
            seconds=settings.jobs_reconcile_interval_seconds + 60
        )

        run_pass(SOURCED)

        assert not [
            ex for ex in _passes(engine, SOURCED) if ex.status is EngineStatus.DELAYED
        ]

    def test_a_failing_source_releases_the_claim(
        self, engine: InlineJobEngine, db_session: Session
    ) -> None:
        def broken():
            raise RuntimeError("source query failed")

        PROBE.on_pending = broken

        with pytest.raises(RuntimeError):
            run_pass(SOURCED)

        db_session.expire_all()
        cursor = db_session.get(ReconcileCursor, SOURCED)
        assert cursor is not None and cursor.holder is None


def _stranded_pass(engine: InlineJobEngine, source: JobKind, executor: str) -> str:
    """A reconcile pass a process was running when it died."""
    nudge(source)
    (stranded,) = _passes(engine, source)
    stranded.status = EngineStatus.RUNNING
    stranded.executor_id = executor
    return stranded.submission.execution_id


class TestSweepLostPasses:
    """A pass a dead process was running holds a reconcile slot until cancelled.

    Reconcile passes are not Jobs, so no repair ever interrupts them, and the
    lane is global: a process killed while its startup passes ran would keep
    every later pass, on every process, from starting.
    """

    def test_cancels_a_pass_stranded_on_a_dead_executor(
        self, engine: InlineJobEngine, make_work_executor
    ) -> None:
        dead = make_work_executor("dead-executor", stale=True)
        stranded = _stranded_pass(engine, SOURCED, dead.executor_id)

        assert sweep_lost_passes() == 1
        assert engine.executions[stranded].status is EngineStatus.CANCELLED

    def test_cancels_a_pass_whose_executor_left_no_record(
        self, engine: InlineJobEngine
    ) -> None:
        stranded = _stranded_pass(engine, SOURCED, "stopped-executor")

        assert sweep_lost_passes() == 1
        assert engine.executions[stranded].status is EngineStatus.CANCELLED

    def test_leaves_this_processs_own_pass_running(
        self, engine: InlineJobEngine
    ) -> None:
        running = _stranded_pass(engine, SOURCED, engine.executor_id)

        assert sweep_lost_passes() == 0
        assert engine.executions[running].status is EngineStatus.RUNNING

    def test_leaves_a_live_executors_pass_running(
        self, engine: InlineJobEngine, make_work_executor
    ) -> None:
        live = make_work_executor("live-executor")
        running = _stranded_pass(engine, SOURCED, live.executor_id)

        assert sweep_lost_passes() == 0
        assert engine.executions[running].status is EngineStatus.RUNNING

    def test_leaves_a_dead_executors_jobs_to_repair(
        self, engine: InlineJobEngine, make_job, make_work_executor
    ) -> None:
        # A Job's execution is repair's to interrupt, with its Job's record.
        dead = make_work_executor("dead-executor", stale=True)
        job = make_job(kind=REQUESTED)
        run_pass(REQUESTED)
        execution = engine.executions[execution_id(job.id, 1, job.execution_epoch)]
        execution.status = EngineStatus.RUNNING
        execution.executor_id = dead.executor_id

        assert sweep_lost_passes() == 0
        assert execution.status is EngineStatus.RUNNING


def _claimed_by(session: Session, holder: str) -> None:
    """A pass over ``SOURCED`` that ``holder`` began and did not release."""
    session.add(
        ReconcileCursor(
            source=SOURCED,
            holder=holder,
            holder_expires_at=utcnow() + timedelta(minutes=2),
        )
    )
    session.commit()


class TestAttemptItsProcessNeverRecorded:
    """A process killed between the engine's acceptance and the Job's record.

    The engine may already have started the attempt, so submitting it again
    answers with an execution nobody runs. Every pass here is the only one.
    """

    @pytest.mark.parametrize(
        ("state", "recorded"), [(JobState.QUEUED, 0), (JobState.INTERRUPTED, 1)]
    )
    def test_one_pass_reruns_it(
        self,
        engine: InlineJobEngine,
        make_job,
        make_work_executor,
        db_session: Session,
        state: JobState,
        recorded: int,
    ) -> None:
        dead = make_work_executor("dead-executor", stale=True)
        job = make_job(kind=REQUESTED, state=state, attempts=recorded)
        _stranded_job(engine, job, dead.executor_id, attempt=recorded + 1)

        run_pass(REQUESTED)
        engine.drain()

        assert _row(db_session, job.id).state is JobState.COMPLETED

    def test_a_live_executors_attempt_is_left_running(
        self,
        engine: InlineJobEngine,
        make_job,
        make_work_executor,
        db_session: Session,
    ) -> None:
        """The submitting request is still between its two writes."""
        live = make_work_executor("live-executor")
        job = make_job(kind=REQUESTED)
        running = _stranded_job(engine, job, live.executor_id, attempt=1)

        run_pass(REQUESTED)

        assert (running.status, _row(db_session, job.id).resubmits) == (
            EngineStatus.RUNNING,
            0,
        )


class TestSweepLostClaims:
    """A process killed inside a pass leaves its claims behind.

    Only the holder releases a claim, so until it expired every pass of the next
    process gave way to a dead one, and the interrupted work waited for a later tick.
    """

    @pytest.mark.parametrize(
        ("holder", "created"), [("dead-executor", 1), ("live-executor", 0), ("own", 0)]
    )
    def test_only_a_dead_process_loses_its_discovery_of_a_lane(
        self,
        db_session: Session,
        engine: InlineJobEngine,
        make_work_executor,
        monkeypatch: pytest.MonkeyPatch,
        holder: str,
        created: int,
    ) -> None:
        make_work_executor("dead-executor", stale=True)
        make_work_executor("live-executor")
        TestPriorityDiscovery.source(engine)
        PROBE.items = _items("a", priority=WorkPriority.INTERACTIVE)
        with monkeypatch.context() as killed:
            if holder != "own":
                killed.setattr(executors, "executor_id", lambda: holder)
            killed.setattr(fences, "release", lambda *_args, **_kwargs: False)
            killed.setattr(
                reconciler_module, "_create_and_submit_all", lambda *_a, **_k: 0
            )
            run_pass(SOURCED, holder="earlier-pass")

        reconciler_module.sweep_lost_work()
        run_pass(SOURCED)

        assert len(_jobs(db_session)) == created

    def test_a_pass_runs_after_its_dead_holder_is_swept(
        self, db_session: Session, engine: InlineJobEngine, make_job, make_work_executor
    ) -> None:
        dead = make_work_executor("dead-executor", stale=True)
        make_job(kind=SOURCED)
        _claimed_by(db_session, dead.executor_id)

        reconciler_module.sweep_lost_work()

        assert run_pass(SOURCED).submitted == 1

    @pytest.mark.parametrize("holder", ["live-executor", "own"])
    def test_a_live_holder_keeps_its_claim(
        self,
        db_session: Session,
        engine: InlineJobEngine,
        make_job,
        make_work_executor,
        holder: str,
    ) -> None:
        make_work_executor("live-executor")
        make_job(kind=SOURCED)
        _claimed_by(db_session, executors.executor_id() if holder == "own" else holder)

        reconciler_module.sweep_lost_work()

        assert run_pass(SOURCED).submitted == 0


def _stranded_job(
    engine: InlineJobEngine,
    job: Job,
    owner: str | None,
    *,
    epoch: str | None = None,
    attempt: int | None = None,
):
    """An actual submitted attempt whose engine settlement was interrupted."""
    epoch = job.execution_epoch if epoch is None else epoch
    attempt = job.attempts if attempt is None else attempt
    identifier = execution_id(job.id, attempt, epoch)
    engine.submit(
        JobSubmission(
            execution_id=identifier,
            job_id=job.id,
            definition=job.kind,
            subject_key=job.subject_key,
            lane=PROBE_LANE,
            priority=job.priority,
            attempt=attempt,
            execution_epoch=epoch,
            routing=Deduplicated(f"{job.kind}|{job.subject_key}"),
        )
    )
    execution = engine.executions[identifier]
    execution.status = EngineStatus.RUNNING
    execution.executor_id = owner
    return execution


class TestSweepLostTerminalAttempts:
    @pytest.mark.parametrize(
        "state", [JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED]
    )
    def test_frees_a_terminal_attempt_on_a_lost_executor(
        self, engine, make_job, make_work_executor, db_session, state
    ):
        dead = make_work_executor("terminal-dead", stale=True)
        job = make_job(
            kind=REQUESTED, state=state, attempts=1, status_json='{"result":"retained"}'
        )
        before = (
            job.state,
            job.status_json,
            job.finished_at,
            job.execution_epoch,
            job.attempts,
        )
        stranded = _stranded_job(engine, job, dead.executor_id)

        assert reconciler_module.sweep_lost_terminal_attempts() == 1

        assert stranded.status is EngineStatus.CANCELLED
        assert engine.lane_depth(PROBE_LANE).running == 0
        row = _row(db_session, job.id)
        assert (
            row.state,
            row.status_json,
            row.finished_at,
            row.execution_epoch,
            row.attempts,
        ) == before
        assert reconciler_module.sweep_lost_terminal_attempts() == 0

    def test_frees_a_slot_a_cancelled_jobs_step_outstays(self, engine, make_job):
        # A cancelled Job's running execution is left to stop on its own; one
        # whose step never checks for withdrawal must not hold its lane forever.
        job = make_job(
            kind=REQUESTED,
            state=JobState.CANCELLED,
            attempts=1,
            updated_at=utcnow()
            - timedelta(seconds=settings.jobs_executor_stale_seconds + 1),
        )
        hung = _stranded_job(engine, job, engine.executor_id)

        assert reconciler_module.sweep_lost_terminal_attempts() == 1

        assert hung.status is EngineStatus.CANCELLED

    def test_frees_a_terminal_attempt_whose_executor_left_no_record(
        self, engine, make_job
    ):
        job = make_job(kind=REQUESTED, state=JobState.COMPLETED, attempts=1)
        stranded = _stranded_job(engine, job, "stopped-executor")

        assert reconciler_module.sweep_lost_terminal_attempts() == 1

        assert stranded.status is EngineStatus.CANCELLED

    @pytest.mark.parametrize(
        "case",
        [
            "live",
            "own",
            "unowned",
            "active",
            "old_epoch",
            "old_attempt",
            "missing",
            "queued",
            "pass",
        ],
    )
    def test_preserves_executions_without_terminal_lost_owner_authority(
        self, engine, make_job, make_work_executor, db_session, case
    ):
        dead = make_work_executor("terminal-dead", stale=True)
        live = make_work_executor("terminal-live")
        job = make_job(
            kind=REQUESTED,
            state=JobState.RUNNING if case == "active" else JobState.COMPLETED,
            attempts=2,
        )
        owner = {
            "live": live.executor_id,
            "own": engine.executor_id,
            "unowned": None,
        }.get(case, dead.executor_id)
        if case == "pass":
            identifier = _stranded_pass(engine, SOURCED, dead.executor_id)
            stranded = engine.executions[identifier]
        else:
            stranded = _stranded_job(
                engine,
                job,
                owner,
                epoch="superseded" if case == "old_epoch" else None,
                attempt=1 if case == "old_attempt" else None,
            )
        if case == "queued":
            stranded.status = EngineStatus.QUEUED
        if case == "missing":
            db_session.delete(job)
            db_session.commit()
        before = stranded.status

        assert reconciler_module.sweep_lost_terminal_attempts() == 0

        assert stranded.status is before

    def test_rechecks_engine_owner_before_cancelling(
        self, engine, make_job, make_work_executor, monkeypatch
    ):
        dead = make_work_executor("terminal-dead", stale=True)
        live = make_work_executor("terminal-live")
        job = make_job(kind=REQUESTED, state=JobState.COMPLETED, attempts=1)
        stranded = _stranded_job(engine, job, dead.executor_id)
        evidence = engine.evidence

        def reassigned(identifiers):
            stranded.executor_id = live.executor_id
            return evidence(identifiers)

        monkeypatch.setattr(engine, "evidence", reassigned)

        assert reconciler_module.sweep_lost_terminal_attempts() == 0

        assert stranded.status is EngineStatus.RUNNING

    def test_preserves_an_executor_that_renews_during_inspection(
        self, engine, make_job, make_work_executor, db_session, monkeypatch
    ):
        dead = make_work_executor("terminal-renewed", stale=True)
        job = make_job(kind=REQUESTED, state=JobState.COMPLETED, attempts=1)
        stranded = _stranded_job(engine, job, dead.executor_id)
        evidence = engine.evidence

        def renewed(identifiers):
            dead.heartbeat_at = utcnow()
            db_session.add(dead)
            db_session.commit()
            return evidence(identifiers)

        monkeypatch.setattr(engine, "evidence", renewed)

        assert reconciler_module.sweep_lost_terminal_attempts() == 0

        assert stranded.status is EngineStatus.RUNNING

    def test_retries_a_failed_engine_cancellation(
        self, engine, make_job, make_work_executor, monkeypatch, caplog
    ):
        dead = make_work_executor("terminal-dead", stale=True)
        job = make_job(kind=REQUESTED, state=JobState.COMPLETED, attempts=1)
        stranded = _stranded_job(engine, job, dead.executor_id)
        cancel = engine.cancel

        def unavailable(_identifier):
            raise OSError("engine temporarily unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(engine, "cancel", unavailable)
            assert reconciler_module.sweep_lost_terminal_attempts() == 0
        assert stranded.status is EngineStatus.RUNNING
        assert "terminal" in caplog.text.lower()

        assert reconciler_module.sweep_lost_terminal_attempts() == 1
        assert stranded.status is EngineStatus.CANCELLED
        assert engine.cancel == cancel

    def test_periodic_tick_recovers_a_terminal_lost_attempt(
        self, engine, make_job, make_work_executor
    ):
        dead = make_work_executor("terminal-dead", stale=True)
        job = make_job(kind=REQUESTED, state=JobState.COMPLETED, attempts=1)
        stranded = _stranded_job(engine, job, dead.executor_id)

        reconciler_module.tick()

        assert stranded.status is EngineStatus.CANCELLED
        assert engine.lane_depth(PROBE_LANE).running == 0

    def test_reaches_valid_terminal_attempts_after_unowned_candidates(
        self, engine, make_job, make_work_executor, monkeypatch
    ):
        monkeypatch.setitem(_overlay, "jobs_reconcile_batch", 2)
        dead = make_work_executor("terminal-dead", stale=True)
        for _ in range(3):
            active = make_job(kind=REQUESTED, state=JobState.RUNNING, attempts=1)
            _stranded_job(engine, active, dead.executor_id)
        terminal = make_job(kind=REQUESTED, state=JobState.COMPLETED, attempts=1)
        stranded = _stranded_job(engine, terminal, dead.executor_id)

        assert reconciler_module.sweep_lost_terminal_attempts() == 1

        assert stranded.status is EngineStatus.CANCELLED
        assert engine.lane_depth(PROBE_LANE).running == 3

    def test_closes_owned_sql_sessions_before_engine_cancellation(
        self, engine, make_job, make_work_executor, db_session, monkeypatch
    ):
        from app.db.session import get_session_factory, override_session_factory
        from tests.fakes.thread_sessions import ThreadBoundSessionFactory

        dead = make_work_executor("terminal-dead", stale=True)
        job = make_job(kind=REQUESTED, state=JobState.COMPLETED, attempts=1)
        stranded = _stranded_job(engine, job, dead.executor_id)
        factory = ThreadBoundSessionFactory(db_session.get_bind())
        previous = get_session_factory()
        cancel = engine.cancel

        def outside_sql(identifier):
            assert factory.active_count == 0
            cancel(identifier)

        override_session_factory(factory)
        try:
            monkeypatch.setattr(engine, "cancel", outside_sql)
            assert reconciler_module.sweep_lost_terminal_attempts() == 1
            assert stranded.status is EngineStatus.CANCELLED
        finally:
            override_session_factory(previous)


class TestSweepLostWork:
    def test_frees_every_kind_of_lost_work(self, engine, make_job, make_work_executor):
        dead = make_work_executor("round-dead", stale=True)
        _stranded_pass(engine, SOURCED, dead.executor_id)
        job = make_job(kind=REQUESTED, state=JobState.COMPLETED, attempts=1)
        _stranded_job(engine, job, dead.executor_id)

        assert reconciler_module.sweep_lost_work() == (1, 1)

    def test_reads_the_engine_once_for_both_sweeps(
        self, engine, make_job, make_work_executor, monkeypatch
    ):
        # Both sweeps run every tick; each used to list the engine's in-flight
        # executions (and the executors) on its own.
        dead = make_work_executor("round-dead", stale=True)
        job = make_job(kind=REQUESTED, state=JobState.COMPLETED, attempts=1)
        _stranded_job(engine, job, dead.executor_id)
        reads: list[None] = []
        active = engine.active

        def counted():
            reads.append(None)
            return active()

        monkeypatch.setattr(engine, "active", counted)

        reconciler_module.sweep_lost_work()

        assert len(reads) == 1


class TestSweepForeignVersions:
    def test_cancels_every_execution_of_another_version(
        self, engine: InlineJobEngine, make_job
    ) -> None:
        job = make_job(kind=REQUESTED)
        run_pass(REQUESTED)
        engine.executions[
            execution_id(job.id, 1, job.execution_epoch)
        ].app_version = "0.0.1-previous"

        assert sweep_foreign_versions() == 1
        assert (
            engine.executions[execution_id(job.id, 1, job.execution_epoch)].status
            is EngineStatus.CANCELLED
        )

    def test_leaves_this_versions_work_running(
        self, engine: InlineJobEngine, make_job
    ) -> None:
        make_job(kind=REQUESTED)
        run_pass(REQUESTED)

        assert sweep_foreign_versions() == 0


class TestInterrupt:
    def test_stale_engine_evidence_cannot_interrupt_a_new_attempt(
        self, db_session, make_job
    ):
        from app.modules.work.reconciler import Reason, _interrupt

        job = make_job(
            kind=JobKind.DERIVATIVES_MESH, state=JobState.RUNNING, attempts=2
        )
        job_id = job.id
        db_session.expunge(job)
        job.attempts = 1

        changed = _interrupt(job, Reason.INTERRUPTED_REPEATEDLY, now=utcnow())

        assert changed is False
        current = db_session.get(Job, job_id)
        assert (current.state, current.attempts, current.resubmits) == (
            JobState.RUNNING,
            2,
            0,
        )


class _PrioritizedSource(_Source):
    def __init__(self):
        self.budgets = []

    def pending_prioritized(self, session, *, now, budget):
        self.budgets.append(budget)
        chosen = []
        for priority, room in [
            (WorkPriority.INTERACTIVE, budget.interactive),
            (WorkPriority.BACKFILL, budget.backfill),
        ]:
            chosen.extend(
                [item for item in PROBE.items if item.priority is priority][:room]
            )
        return chosen[: budget.total]


class TestPriorityDiscovery:
    @staticmethod
    def source(engine):
        from dataclasses import replace

        source = _PrioritizedSource()
        definition = engine.catalog.definitions[SOURCED]
        engine.catalog.definitions[SOURCED] = replace(definition, source=source)
        return source

    def test_a_batch_spends_the_lane_budget_it_read_once(
        self, engine, db_session, monkeypatch
    ):
        from app.modules.work import reconciler

        self.source(engine)
        PROBE.items = _items("a/i", "b/i", priority=WorkPriority.INTERACTIVE)
        # Discovery saw room for two; by the write transaction one was taken.
        reads = []

        def budget(_session, _definition):
            reads.append(None)
            if len(reads) == 1:
                return reconciler.DiscoveryBudget(total=2, interactive=2, backfill=0)
            return reconciler.DiscoveryBudget(total=1, interactive=1, backfill=0)

        monkeypatch.setattr(reconciler, "_discovery_budget", budget)

        result = run_pass(SOURCED)

        assert [job.subject_key for job in _jobs(db_session)] == ["a/i"]
        assert result.outcomes[reconciler.PassNote.LANE_FULL] == 1

    def test_backfill_headroom_cannot_hide_interactive_intent(
        self, engine, db_session, make_job
    ):
        source = self.source(engine)
        for index in range(engine.catalog.lanes[PROBE_LANE].headroom):
            make_job(
                kind=REQUESTED, subject=f"old/{index}", priority=WorkPriority.BACKFILL
            )
        PROBE.items = _items("new", priority=WorkPriority.INTERACTIVE)
        run_pass(SOURCED)
        assert source.budgets
        assert source.budgets[0].backfill == 0
        assert source.budgets[0].interactive == 1
        (created,) = _jobs(db_session)
        assert created.subject_key == "new"
        assert created.priority is WorkPriority.INTERACTIVE

    def test_interactive_queue_preserves_a_backfill_discovery_slot(
        self, engine, db_session, make_job
    ):
        source = self.source(engine)
        make_job(
            kind=REQUESTED,
            subject="interactive/queued",
            priority=WorkPriority.INTERACTIVE,
        )
        PROBE.items = _items("backfill/new", priority=WorkPriority.BACKFILL)
        run_pass(SOURCED)
        assert source.budgets
        assert source.budgets[0].interactive == 0
        assert source.budgets[0].backfill == 1
        (created,) = _jobs(db_session)
        assert created.priority is WorkPriority.BACKFILL

    @pytest.mark.parametrize("state", [JobState.QUEUED, JobState.INTERRUPTED])
    def test_shared_lane_priority_quotas_bound_durable_pending_jobs(
        self, engine, db_session, make_job, state
    ):
        source = self.source(engine)
        for priority in (WorkPriority.INTERACTIVE, WorkPriority.BACKFILL):
            make_job(
                kind=REQUESTED, subject=priority.value, priority=priority, state=state
            )
        PROBE.items = _items("new/i", priority=WorkPriority.INTERACTIVE) + _items(
            "new/b", priority=WorkPriority.BACKFILL
        )
        run_pass(SOURCED)
        assert _jobs(db_session) == []
        assert source.budgets == []

    def test_running_jobs_do_not_consume_pending_discovery_slots(
        self, engine, db_session, make_job
    ):
        source = self.source(engine)
        make_job(
            kind=REQUESTED,
            subject="running/i",
            priority=WorkPriority.INTERACTIVE,
            state=JobState.RUNNING,
            attempts=1,
        )
        PROBE.items = _items("new/i", priority=WorkPriority.INTERACTIVE) + _items(
            "new/b", priority=WorkPriority.BACKFILL
        )
        run_pass(SOURCED)
        assert source.budgets
        assert source.budgets[0].interactive == 1
        assert source.budgets[0].backfill == 1
        assert source.budgets[0].total == 2
        assert {row.priority for row in _jobs(db_session)} == {
            WorkPriority.INTERACTIVE,
            WorkPriority.BACKFILL,
        }

    def test_running_backfill_holds_its_single_admission_slot(
        self, engine, db_session, make_job
    ):
        source = self.source(engine)
        make_job(
            kind=REQUESTED,
            subject="running/b",
            priority=WorkPriority.BACKFILL,
            state=JobState.RUNNING,
            attempts=1,
        )
        PROBE.items = _items("new/i", priority=WorkPriority.INTERACTIVE) + _items(
            "new/b", priority=WorkPriority.BACKFILL
        )
        run_pass(SOURCED)
        assert source.budgets
        assert source.budgets[0].interactive == 1
        assert source.budgets[0].backfill == 0
        assert source.budgets[0].total == 1
        (created,) = _jobs(db_session)
        assert created.subject_key == "new/i"
        assert created.priority is WorkPriority.INTERACTIVE


@pytest.fixture
def priority_admission_vault(tmp_path):
    from sqlalchemy import event
    from sqlmodel import SQLModel, create_engine

    from app.db.session import (
        SQLiteSessionFactory,
        _set_sqlite_pragmas,
        get_session_factory,
        override_session_factory,
    )

    database = create_engine(
        f"sqlite:///{tmp_path / 'priority-admission.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    event.listen(database, "connect", _set_sqlite_pragmas)
    SQLModel.metadata.create_all(database)
    previous = get_session_factory()
    factory = SQLiteSessionFactory(database)
    override_session_factory(factory)
    try:
        yield factory
    finally:
        override_session_factory(previous)
        database.dispose()


class TestPriorityAdmission:
    def test_discovers_pending_items_after_a_competing_lane_pass_releases_its_fence(
        self, engine, db_session
    ):
        from app.modules.work import fences

        TestPriorityDiscovery.source(engine)
        PROBE.items = _items("waiting/i", priority=WorkPriority.INTERACTIVE)
        name = f"discovery:{PROBE_LANE.value}"
        fences.acquire(name, holder="other-pass", reason="shared lane discovery")

        run_pass(SOURCED)
        assert _jobs(db_session) == []
        fences.release(name, holder="other-pass")
        engine.advance(settings.jobs_paced_discovery_seconds)
        engine.run_one()

        assert [row.subject_key for row in _jobs(db_session)] == ["waiting/i"]

    def test_concurrent_sources_share_one_interactive_queue_slot(
        self, priority_admission_vault, engine, db_session, monkeypatch
    ):
        from concurrent.futures import ThreadPoolExecutor
        from contextvars import copy_context
        from dataclasses import replace
        from threading import Barrier

        from app.modules.work.reconciler import PassResult, _discover

        barrier = Barrier(2)

        class ConcurrentSource(_Source):
            def __init__(self, subject):
                self.subject = subject

            def pending_prioritized(self, session, *, now, budget):
                barrier.wait(timeout=5)
                return [WorkItem(self.subject, priority=WorkPriority.INTERACTIVE)]

        definitions = []
        for kind in (SOURCED, REQUESTED):
            definition = replace(
                engine.catalog.definitions[kind],
                source=ConcurrentSource(f"concurrent/{kind.value}"),
            )
            engine.catalog.definitions[kind] = definition
            definitions.append(definition)
        monkeypatch.setattr("app.modules.work.reconciler.submit", lambda _job: None)

        def discover(definition):
            from app.db.session import override_session_factory

            override_session_factory(priority_admission_vault)
            _discover(definition, now=utcnow(), result=PassResult())

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(copy_context().run, discover, definition)
                for definition in definitions
            ]
            for future in futures:
                future.result(timeout=10)
        db_session.expire_all()
        queued = db_session.exec(
            select(Job).where(
                Job.state == JobState.QUEUED,
                Job.priority == WorkPriority.INTERACTIVE,
            )
        ).all()
        assert len(queued) == 1
        assert queued[0].kind in (SOURCED, REQUESTED)

    def test_admission_rechecks_pending_counts_after_source_discovery(
        self, engine, db_session, make_job, monkeypatch
    ):
        from dataclasses import replace

        from app.modules.work.reconciler import PassResult, _discover

        class ArrivingSource(_Source):
            def pending_prioritized(self, session, *, now, budget):
                make_job(
                    kind=REQUESTED,
                    subject="arrived/i",
                    priority=WorkPriority.INTERACTIVE,
                )
                return [WorkItem("late/i", priority=WorkPriority.INTERACTIVE)]

        definition = replace(
            engine.catalog.definitions[SOURCED], source=ArrivingSource()
        )
        monkeypatch.setattr("app.modules.work.reconciler.submit", lambda _job: None)
        _discover(definition, now=utcnow(), result=PassResult())
        assert _jobs(db_session) == []
        assert len(_jobs(db_session, REQUESTED)) == 1

    @pytest.mark.parametrize("authority", ["expired", "replaced"])
    def test_lost_holder_cannot_admit_work(
        self, engine, db_session, monkeypatch, authority
    ):
        from app.db.models import WorkFence
        from app.modules.work.reconciler import (
            PassNote,
            PassResult,
            _create_and_submit_all,
            _DiscoveryLease,
        )

        now = utcnow()
        name = f"discovery:{PROBE_LANE.value}"
        db_session.add(
            WorkFence(
                name=name,
                holder="old" if authority == "expired" else "replacement",
                reason="qualification",
                acquired_at=now,
                heartbeat_at=now,
                expires_at=now
                + timedelta(seconds=-1 if authority == "expired" else 60),
            )
        )
        db_session.commit()
        submissions = []
        monkeypatch.setattr("app.modules.work.reconciler.submit", submissions.append)
        result = PassResult()
        created = _create_and_submit_all(
            engine.catalog.definitions[SOURCED],
            [WorkItem("lost/i", priority=WorkPriority.INTERACTIVE)],
            now=now,
            result=result,
            lease=_DiscoveryLease(name, "old"),
        )
        assert created == 0
        assert _jobs(db_session) == []
        assert submissions == []
        assert result.outcomes[PassNote.CLAIMED_ELSEWHERE] == 1
        assert result.full is False
        db_session.expire_all()
        retained = db_session.get(WorkFence, name)
        assert retained is not None
        assert retained.holder == ("old" if authority == "expired" else "replacement")

    def test_previous_pass_cannot_release_a_replacement_holder(
        self, engine, db_session, monkeypatch
    ):
        from app.db.models import WorkFence
        from app.modules.work import reconciler

        TestPriorityDiscovery.source(engine)
        PROBE.items = _items("retained/i", priority=WorkPriority.INTERACTIVE)
        original = reconciler._create_and_submit_all

        def replace_holder(definition, items, *, now, result, lease):
            assert lease is not None
            row = db_session.get(WorkFence, lease.name)
            assert row is not None and row.holder == lease.holder
            row.holder = "replacement"
            row.expires_at = utcnow() + timedelta(seconds=60)
            db_session.add(row)
            db_session.commit()
            return original(definition, items, now=now, result=result, lease=lease)

        monkeypatch.setattr(reconciler, "_create_and_submit_all", replace_holder)
        result = reconciler.PassResult()
        reconciler._discover(
            engine.catalog.definitions[SOURCED], now=utcnow(), result=result
        )
        assert _jobs(db_session) == []
        assert result.full is False
        db_session.expire_all()
        retained = db_session.get(WorkFence, f"discovery:{PROBE_LANE.value}")
        assert retained is not None and retained.holder == "replacement"
        assert [item.subject_key for item in PROBE.items] == ["retained/i"]

    def test_create_error_releases_the_discovery_fence(
        self, engine, db_session, monkeypatch
    ):
        from app.db.models import WorkFence
        from app.modules.work import reconciler

        TestPriorityDiscovery.source(engine)
        PROBE.items = _items("retained/i", priority=WorkPriority.INTERACTIVE)

        def fail_create(**_kwargs):
            raise ValueError("qualification create failure")

        monkeypatch.setattr(reconciler.jobs, "create", fail_create)
        result = reconciler.PassResult()
        with pytest.raises(ValueError, match="qualification create failure"):
            reconciler._discover(
                engine.catalog.definitions[SOURCED], now=utcnow(), result=result
            )
        assert _jobs(db_session) == []
        assert db_session.get(WorkFence, f"discovery:{PROBE_LANE.value}") is None
        assert result.full is False
        assert [item.subject_key for item in PROBE.items] == ["retained/i"]


class TestFIFORecovery:
    @staticmethod
    def configure(engine):
        from app.modules.work.contracts import LaneOrder

        engine.catalog.lanes[PROBE_LANE] = Lane(
            PROBE_LANE, 2, queue_order=LaneOrder.FIFO
        )

    def test_legacy_backfill_queue_recovers_one_oldest_attempt(
        self, engine, db_session, make_job
    ):
        self.configure(engine)
        now = utcnow()
        backlog = [
            make_job(
                kind=REQUESTED,
                subject=f"legacy/{index}",
                priority=WorkPriority.BACKFILL,
                created_at=now - timedelta(minutes=3 - index),
                updated_at=now - timedelta(minutes=3 - index),
            )
            for index in range(3)
        ]
        identities = [(row.id, row.execution_epoch) for row in backlog]
        result = run_pass(REQUESTED)
        assert result.submitted == 1
        assert result.deferred == 2
        assert [_row(db_session, identity).attempts for identity, _ in identities] == [
            1,
            0,
            0,
        ]
        assert execution_id(identities[0][0], 1, identities[0][1]) in engine.executions
        assert all(
            execution_id(identity, 1, epoch) not in engine.executions
            for identity, epoch in identities[1:]
        )
        assert all(
            _row(db_session, identity).state is JobState.QUEUED
            for identity, _ in identities
        )

    def test_running_backfill_blocks_another_definition_recovery(
        self, engine, db_session, make_job
    ):
        self.configure(engine)
        running = make_job(
            kind=REQUESTED, subject="running/b", priority=WorkPriority.BACKFILL
        )
        running_id, running_epoch = running.id, running.execution_epoch
        run_pass(REQUESTED)
        engine.executions[
            execution_id(running_id, 1, running_epoch)
        ].status = EngineStatus.RUNNING
        row = _row(db_session, running_id)
        row.state = JobState.RUNNING
        db_session.add(row)
        db_session.commit()
        older = make_job(
            kind=SOURCED,
            subject="old/b",
            priority=WorkPriority.BACKFILL,
            created_at=utcnow() - timedelta(days=1),
        )
        interactive = make_job(
            kind=SOURCED, subject="new/i", priority=WorkPriority.INTERACTIVE
        )
        older_id, interactive_id = older.id, interactive.id
        result = run_pass(SOURCED)
        assert result.submitted == 1
        assert result.deferred == 1
        assert _row(db_session, older_id).attempts == 0
        assert _row(db_session, older_id).state is JobState.QUEUED
        assert _row(db_session, interactive_id).attempts == 1
        assert _row(db_session, running_id).attempts == 1
        assert (
            engine.executions[execution_id(running_id, 1, running_epoch)].status
            is EngineStatus.RUNNING
        )

    def test_settled_backfill_releases_the_next_oldest_attempt(
        self, engine, db_session, make_job
    ):
        self.configure(engine)
        first = make_job(
            kind=REQUESTED, subject="first/b", priority=WorkPriority.BACKFILL
        )
        first_id, first_epoch = first.id, first.execution_epoch
        run_pass(REQUESTED)
        second = make_job(
            kind=REQUESTED, subject="second/b", priority=WorkPriority.BACKFILL
        )
        second_id, second_epoch = second.id, second.execution_epoch
        engine.executions[
            execution_id(first_id, 1, first_epoch)
        ].status = EngineStatus.SUCCEEDED
        result = run_pass(REQUESTED)
        assert result.completed == 1
        assert result.submitted == 1
        assert _row(db_session, first_id).state is JobState.COMPLETED
        assert _row(db_session, second_id).attempts == 1
        assert execution_id(second_id, 1, second_epoch) in engine.executions

    @pytest.mark.parametrize("backlog_size", [10, 100])
    def test_backfill_recovery_selects_one_owner_per_pending_batch(
        self, engine, db_session, make_job, backlog_size
    ):
        from sqlalchemy import event

        self.configure(engine)
        now = utcnow()
        backlog = [
            make_job(
                kind=REQUESTED,
                subject=f"legacy/batch/{index}",
                priority=WorkPriority.BACKFILL,
                created_at=now + timedelta(microseconds=index),
                updated_at=now + timedelta(microseconds=index),
            )
            for index in range(backlog_size)
        ]
        identities = [row.id for row in backlog]
        owner_selections = []

        def capture_owner(
            _connection, _cursor, statement, _parameters, _context, _executemany
        ):
            sql = " ".join(statement.lower().split())
            if (
                sql.startswith("select ")
                and "order by case" in sql
                and "jobs.created_at" in sql
            ):
                owner_selections.append(sql)

        database = db_session.get_bind()
        event.listen(database, "before_cursor_execute", capture_owner)
        try:
            result = run_pass(REQUESTED)
        finally:
            event.remove(database, "before_cursor_execute", capture_owner)
        assert len(owner_selections) == 1
        assert result.submitted == 1
        assert result.deferred == backlog_size - 1
        assert [_row(db_session, identity).attempts for identity in identities] == [
            1,
            *([0] * (backlog_size - 1)),
        ]
        assert all(
            _row(db_session, identity).state is JobState.QUEUED
            for identity in identities
        )

    @staticmethod
    def complete_recovered_backfill(engine, db_session, identities):
        for _ in range(6):
            for identity, epoch in identities:
                execution = engine.executions.get(execution_id(identity, 1, epoch))
                if execution is not None:
                    execution.status = EngineStatus.SUCCEEDED
            run_pass(REQUESTED)
            if all(
                _row(db_session, identity).state is JobState.COMPLETED
                for identity, _ in identities
            ):
                break

    def test_oldest_recovery_owner_cannot_be_hidden_by_the_page(
        self, engine, db_session, make_job, monkeypatch
    ):
        self.configure(engine)
        monkeypatch.setitem(_overlay, "jobs_reconcile_batch", 2)
        now = utcnow()
        oldest = make_job(
            kind=REQUESTED,
            subject="oldest/outside-page",
            priority=WorkPriority.BACKFILL,
            created_at=now - timedelta(days=3),
            updated_at=now,
        )
        others = [
            make_job(
                kind=REQUESTED,
                subject=f"newer/page/{index}",
                priority=WorkPriority.BACKFILL,
                created_at=now - timedelta(days=2 - index),
                updated_at=now - timedelta(minutes=3 - index),
            )
            for index in range(2)
        ]
        identities = [(row.id, row.execution_epoch) for row in [oldest, *others]]
        result = run_pass(REQUESTED)
        assert result.submitted == 1
        assert _row(db_session, oldest.id).attempts == 1
        assert [_row(db_session, row.id).attempts for row in others] == [0, 0]
        self.complete_recovered_backfill(engine, db_session, identities)
        assert all(
            _row(db_session, identity).state is JobState.COMPLETED
            for identity, _ in identities
        )
        assert [_row(db_session, identity).attempts for identity, _ in identities] == [
            1,
            1,
            1,
        ]

    def test_exhausted_cached_owner_releases_the_next_attempt(
        self, engine, db_session, make_job
    ):
        self.configure(engine)
        exhausted = _stale(
            make_job,
            priority=WorkPriority.BACKFILL,
            resubmits=settings.jobs_max_resubmits,
            created_at=utcnow() - timedelta(days=1),
        )
        exhausted_id = exhausted.id
        next_job = make_job(
            kind=REQUESTED, subject="after-exhausted/b", priority=WorkPriority.BACKFILL
        )
        next_id, next_epoch = next_job.id, next_job.execution_epoch
        result = run_pass(REQUESTED)
        assert result.interrupted == 1
        assert result.failed == 1
        assert result.submitted == 1
        failed = _row(db_session, exhausted_id)
        assert failed.state is JobState.FAILED
        assert failed.attempts == 1
        assert failed.resubmits == settings.jobs_max_resubmits + 1
        assert _row(db_session, next_id).attempts == 1
        assert _row(db_session, next_id).state is JobState.QUEUED
        assert execution_id(next_id, 1, next_epoch) in engine.executions
        assert PROBE.failures == [(failed.subject_key, "interrupted_repeatedly")]

    @pytest.mark.parametrize("terminal", [JobState.FAILED, JobState.CANCELLED])
    def test_public_retry_preserves_accepted_queued_backfill_authority(
        self, engine, db_session, make_job, make_user, terminal
    ):
        from app.modules.work import service
        from app.modules.work.contracts import LaneOrder

        engine.catalog.lanes[PROBE_LANE] = Lane(
            PROBE_LANE, 1, queue_order=LaneOrder.FIFO
        )
        actor = make_user()
        old = make_job(
            kind=REQUESTED,
            subject="older/retried/b",
            owner=actor,
            priority=WorkPriority.BACKFILL,
            state=terminal,
            attempts=1,
            created_at=utcnow() - timedelta(days=2),
        )
        old_id, original_epoch = old.id, old.execution_epoch
        running = make_job(
            kind=REQUESTED, subject="running/i", priority=WorkPriority.INTERACTIVE
        )
        running_id, running_epoch = running.id, running.execution_epoch
        run_pass(REQUESTED)
        engine.executions[
            execution_id(running_id, 1, running_epoch)
        ].status = EngineStatus.RUNNING
        running_row = _row(db_session, running_id)
        running_row.state = JobState.RUNNING
        db_session.add(running_row)
        db_session.commit()
        accepted = make_job(
            kind=REQUESTED, subject="accepted/queued/b", priority=WorkPriority.BACKFILL
        )
        accepted_id, accepted_epoch = accepted.id, accepted.execution_epoch
        run_pass(REQUESTED)
        accepted_execution = execution_id(accepted_id, 1, accepted_epoch)
        accepted_evidence = engine.evidence([accepted_execution])
        assert accepted_evidence[accepted_execution].status is EngineStatus.QUEUED
        assert _row(db_session, accepted_id).submitted_epoch == accepted_epoch
        later = make_job(
            kind=REQUESTED, subject="later/i", priority=WorkPriority.INTERACTIVE
        )
        later_id, later_epoch = later.id, later.execution_epoch
        retry_status = service.retry(old_id, actor=actor)
        retried_epoch = _row(db_session, old_id).execution_epoch
        assert retry_status.state is JobState.QUEUED
        assert retried_epoch != original_epoch

        result = run_pass(REQUESTED)

        assert result.submitted == 1
        assert _row(db_session, old_id).attempts == 1
        assert _row(db_session, old_id).submitted_epoch == original_epoch
        assert execution_id(old_id, 2, retried_epoch) not in engine.executions
        assert _row(db_session, accepted_id).attempts == 1
        assert (
            engine.evidence([accepted_execution])[accepted_execution].status
            is EngineStatus.QUEUED
        )
        assert _row(db_session, later_id).attempts == 1
        assert execution_id(later_id, 1, later_epoch) in engine.executions
        assert _row(db_session, running_id).state is JobState.RUNNING

    @staticmethod
    def crash_after_backfill_acceptance(
        original_submit, backfill_id, retry_id, actor, observed, submission
    ):
        from app.modules.work import service
        from app.modules.work.contracts import JobSubmission

        outcome = original_submit(submission)
        if isinstance(submission, JobSubmission) and submission.job_id == backfill_id:
            service.retry(retry_id, actor=actor)
            observed.append(run_pass(REQUESTED))
            raise RuntimeError("worker crashed after actual engine acceptance")
        return outcome

    def test_acceptance_before_recording_keeps_backfill_authority(
        self, engine, db_session, make_job, make_user, monkeypatch
    ):
        from functools import partial

        self.configure(engine)
        actor = make_user()
        old = make_job(
            kind=REQUESTED,
            subject="old/retried/b",
            owner=actor,
            priority=WorkPriority.BACKFILL,
            state=JobState.FAILED,
            attempts=1,
            created_at=utcnow() - timedelta(days=2),
        )
        old_id = old.id
        current = make_job(
            kind=SOURCED,
            subject="accepted/before-recording",
            priority=WorkPriority.BACKFILL,
        )
        current_id, current_epoch = current.id, current.execution_epoch
        interactive = make_job(
            kind=REQUESTED,
            subject="interactive/during-acceptance",
            priority=WorkPriority.INTERACTIVE,
        )
        interactive_id = interactive.id
        observed = []
        original_submit = engine.submit
        monkeypatch.setattr(
            engine,
            "submit",
            partial(
                self.crash_after_backfill_acceptance,
                original_submit,
                current_id,
                old_id,
                actor,
                observed,
            ),
        )

        crashed = run_pass(SOURCED)

        assert crashed.submitted == 0
        assert crashed.deferred == 1
        (during_acceptance,) = observed
        assert during_acceptance.submitted == 1
        assert _row(db_session, interactive_id).attempts == 1
        assert _row(db_session, old_id).attempts == 1
        retried_epoch = _row(db_session, old_id).execution_epoch
        assert execution_id(old_id, 2, retried_epoch) not in engine.executions
        unrecorded = _row(db_session, current_id)
        assert unrecorded.attempts == 0
        assert unrecorded.submitted_epoch is None
        assert unrecorded.backfill_admission_epoch == current_epoch
        accepted_id = execution_id(current_id, 1, current_epoch)
        accepted_execution = engine.executions[accepted_id]
        assert accepted_execution.status is EngineStatus.QUEUED
        monkeypatch.setattr(engine, "submit", original_submit)

        run_pass(REQUESTED)
        recovered = run_pass(SOURCED)

        assert _row(db_session, old_id).attempts == 1
        assert recovered.submitted == 1
        recorded = _row(db_session, current_id)
        assert recorded.attempts == 1
        assert recorded.submitted_epoch == current_epoch
        assert recorded.backfill_admission_epoch == current_epoch
        assert engine.executions[accepted_id] is accepted_execution

    def test_busy_lane_fence_defers_backfill_without_blocking_interactive(
        self, engine, db_session, make_job
    ):
        from app.db.models import WorkFence
        from app.modules.work import fences

        self.configure(engine)
        backfill = make_job(
            kind=REQUESTED, subject="busy/b", priority=WorkPriority.BACKFILL
        )
        interactive = make_job(
            kind=REQUESTED, subject="busy/i", priority=WorkPriority.INTERACTIVE
        )
        backfill_id = backfill.id
        interactive_id, interactive_epoch = interactive.id, interactive.execution_epoch
        name = f"discovery:{PROBE_LANE.value}"
        fences.acquire(name, holder="other-pass", reason="qualify busy repair")

        result = run_pass(REQUESTED)

        assert result.submitted == 1
        assert result.deferred == 1
        assert result.full is False
        pending = _row(db_session, backfill_id)
        assert pending.state is JobState.QUEUED
        assert pending.attempts == 0
        assert pending.backfill_admission_epoch is None
        assert _row(db_session, interactive_id).attempts == 1
        assert execution_id(interactive_id, 1, interactive_epoch) in engine.executions
        held = db_session.get(WorkFence, name)
        assert held is not None and held.holder == "other-pass"


class TestDiscoveryWaitsForAdditions:
    """``DuringAdditions.WAITS``: discovery holds back while the library grows."""

    @staticmethod
    def _created(session: Session, kind: JobKind) -> list[Job]:
        return list(session.exec(select(Job).where(Job.kind == kind)).all())

    def test_holds_back_while_an_addition_is_active(
        self, additions_engine, make_job, db_session: Session
    ) -> None:
        from app.modules.work.reconciler import PassNote

        from .conftest import ADDING, WAITING

        make_job(kind=ADDING, state=JobState.RUNNING, attempts=1)

        result = run_pass(WAITING)

        assert (self._created(db_session, WAITING), result.outcomes) == (
            [],
            {PassNote.WAITING_FOR_ADDITIONS.value: 1},
        )

    def test_finds_work_once_no_addition_is_active(
        self, additions_engine, make_job, db_session: Session
    ) -> None:
        from .conftest import ADDING, WAITING

        make_job(kind=ADDING, state=JobState.COMPLETED)

        run_pass(WAITING)

        assert len(self._created(db_session, WAITING)) == 1

    def test_work_that_does_not_wait_is_found_meanwhile(
        self, additions_engine, make_job, db_session: Session
    ) -> None:
        from .conftest import ADDING, EAGER

        make_job(kind=ADDING, state=JobState.RUNNING, attempts=1)

        run_pass(EAGER)

        assert len(self._created(db_session, EAGER)) == 1


class TestDiscoveryYieldsToInteractiveWork:
    """``yields_to``: discovery holds back while a person waits on other work."""

    def test_runs_beside_running_interactive_work(
        self, yielding_engine, make_job, db_session: Session
    ) -> None:
        from .conftest import INTERACTIVE_WORK, YIELDING

        make_job(kind=INTERACTIVE_WORK, state=JobState.RUNNING, attempts=1)

        run_pass(YIELDING)

        assert len(TestDiscoveryWaitsForAdditions._created(db_session, YIELDING)) == 1

    @pytest.mark.parametrize("state", [JobState.QUEUED, JobState.INTERRUPTED])
    def test_holds_back_while_interactive_work_waits_for_a_slot(
        self, yielding_engine, make_job, db_session: Session, state: JobState
    ) -> None:
        from .conftest import INTERACTIVE_WORK, YIELDING

        make_job(kind=INTERACTIVE_WORK, state=JobState.RUNNING, subject="artifact/2")
        make_job(kind=INTERACTIVE_WORK, state=state)

        result = run_pass(YIELDING)

        assert (
            TestDiscoveryWaitsForAdditions._created(db_session, YIELDING),
            result.outcomes,
        ) == ([], {reconciler_module.PassNote.YIELDING_TO_INTERACTIVE.value: 1})

    def test_runs_beside_backfill_jobs(
        self, yielding_engine, make_job, db_session: Session
    ) -> None:
        from .conftest import INTERACTIVE_WORK, YIELDING

        make_job(
            kind=INTERACTIVE_WORK,
            state=JobState.RUNNING,
            attempts=1,
            priority=WorkPriority.BACKFILL,
        )

        run_pass(YIELDING)

        assert len(TestDiscoveryWaitsForAdditions._created(db_session, YIELDING)) == 1

    @pytest.mark.parametrize("owes", [True, False], ids=["owed", "caught-up"])
    def test_holds_back_for_interactive_work_not_yet_made_into_jobs(
        self, yielding_engine, db_session: Session, owes: bool
    ) -> None:
        # Between two discovery batches an import's mesh work has no active
        # Job; projected in that gap, search ran beside the rest of it.
        from dataclasses import replace

        from .conftest import INTERACTIVE_WORK, YIELDING

        class Owing:
            def pending(self, session, *, now, limit):
                return []

            def next_due(self, session, *, now):
                return None

            def owes_interactive(self, session, *, now):
                return owes

        definitions = yielding_engine.catalog.definitions
        definitions[INTERACTIVE_WORK] = replace(
            definitions[INTERACTIVE_WORK], source=Owing()
        )

        result = run_pass(YIELDING)

        created = TestDiscoveryWaitsForAdditions._created(db_session, YIELDING)
        assert len(created) == (0 if owes else 1)
        assert result.outcomes.get(
            reconciler_module.PassNote.YIELDING_TO_INTERACTIVE.value
        ) == (1 if owes else None)

    def test_holds_back_when_owed_work_enters_the_queue(
        self, yielding_engine, make_job, db_session: Session
    ) -> None:
        from dataclasses import replace

        from .conftest import INTERACTIVE_WORK, YIELDING

        class Materializing:
            def pending(self, session, *, now, limit):
                return []

            def next_due(self, session, *, now):
                return None

            def owes_interactive(self, session, *, now):
                # Discovery on another connection makes this intent visible
                # as a queued Job before the backlog read observes it.
                make_job(kind=INTERACTIVE_WORK)
                return False

        definitions = yielding_engine.catalog.definitions
        definitions[INTERACTIVE_WORK] = replace(
            definitions[INTERACTIVE_WORK], source=Materializing()
        )

        run_pass(YIELDING)

        assert TestDiscoveryWaitsForAdditions._created(db_session, YIELDING) == []

    def test_finds_work_once_no_interactive_job_is_active(
        self, yielding_engine, make_job, db_session: Session
    ) -> None:
        from .conftest import INTERACTIVE_WORK, YIELDING

        make_job(kind=INTERACTIVE_WORK, state=JobState.COMPLETED)

        run_pass(YIELDING)

        assert len(TestDiscoveryWaitsForAdditions._created(db_session, YIELDING)) == 1


class TestPacedDiscovery:
    """``DuringAdditions.PACED``: discovery looks at a pace while the library grows."""

    @staticmethod
    def _delays(engine: InlineJobEngine, source: JobKind) -> list[float | None]:
        return [
            execution.submission.delay_seconds for execution in _passes(engine, source)
        ]

    def test_finds_work_while_an_addition_is_active(
        self, additions_engine, make_job, db_session: Session
    ) -> None:
        from .conftest import ADDING, PACED

        make_job(kind=ADDING, state=JobState.RUNNING, attempts=1)

        run_pass(PACED)

        assert len(TestDiscoveryWaitsForAdditions._created(db_session, PACED)) == 1

    def test_comes_back_after_the_pause_while_the_addition_goes_on(
        self, additions_engine, make_job
    ) -> None:
        from .conftest import ADDING, PACED

        _overlay["jobs_paced_discovery_seconds"] = 3.5
        make_job(kind=ADDING, state=JobState.RUNNING, attempts=1)

        run_pass(PACED)

        assert self._delays(additions_engine, PACED) == [3.5]

    def test_does_not_come_back_once_no_addition_is_active(
        self, additions_engine, make_job
    ) -> None:
        from .conftest import ADDING, PACED

        make_job(kind=ADDING, state=JobState.COMPLETED)

        run_pass(PACED)

        assert self._delays(additions_engine, PACED) == []


class TestBatchedInteractiveRefills:
    @pytest.fixture
    def batched(self, engine):
        from dataclasses import replace

        TestPriorityDiscovery.source(engine)
        definition = _definition(SOURCED)
        engine.catalog.definitions[SOURCED] = replace(
            definition, batch_interactive_discovery=True
        )
        engine.catalog.lanes[PROBE_LANE] = Lane(PROBE_LANE, 2)
        return engine

    def test_arrival_racing_the_last_claim_keeps_its_own_wakeup(
        self, priority_admission_vault, batched
    ):
        from concurrent.futures import ThreadPoolExecutor
        from dataclasses import replace
        from threading import Event

        from app.db.models import Model
        from app.db.session import override_session_factory
        from app.modules.work.runner import _begin
        from app.modules.work.submission import nudge_after_commit
        from tests.factories import build_job, build_model

        drained, writing = Event(), Event()

        class Arrivals(_PrioritizedSource):
            def owes_interactive(self, session, *, now):
                if session.exec(select(Model.id)).first() is not None:
                    return True
                drained.set()
                assert writing.wait(timeout=5)
                return False

            def pending_prioritized(self, session, *, now, budget):
                return [
                    WorkItem(f"new/{i}", priority=WorkPriority.INTERACTIVE)
                    for i in session.exec(select(Model.id).limit(budget.interactive))
                ]

        definitions = batched.catalog.definitions
        definitions[SOURCED] = replace(_definition(SOURCED), source=Arrivals())
        definitions[REQUESTED] = replace(_definition(REQUESTED), yields_to=(SOURCED,))
        with priority_admission_vault.scoped_session() as session:
            last = build_job(session, kind=SOURCED, attempts=1)
            identity = last.id, last.execution_epoch

        def arrive():
            override_session_factory(priority_admission_vault)
            assert drained.wait(timeout=5)
            with priority_admission_vault.scoped_session() as session:
                nudge_after_commit(session, SOURCED)
                writing.set()
                model = build_model(session)
                session.commit()
                return model.id

        with ThreadPoolExecutor(max_workers=1) as pool:
            arriving = pool.submit(arrive)
            assert _begin(identity[0], 1, identity[1]) is not None
            model_id = arriving.result(timeout=5)

        assert len(_passes(batched, SOURCED)) == 1
        run_pass(SOURCED)
        with priority_admission_vault.scoped_session() as session:
            assert [
                job.subject_key for job in _jobs(session) if job.id != identity[0]
            ] == [f"new/{model_id}"]

    def test_concurrent_claims_queue_one_pass_at_the_low_water_mark(
        self, priority_admission_vault, batched
    ):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        from app.db.session import override_session_factory
        from app.modules.work.runner import _begin
        from tests.factories import build_job

        with priority_admission_vault.scoped_session() as session:
            jobs = [build_job(session, kind=SOURCED, attempts=1) for _ in range(4)]
            claims = [(row.id, row.execution_epoch) for row in jobs[:2]]
            expected = {row.subject_key for row in jobs[2:]}

        starting = Barrier(len(claims))

        def claim(identity):
            override_session_factory(priority_admission_vault)
            starting.wait(timeout=5)
            job_id, epoch = identity
            return _begin(job_id, 1, epoch)

        with ThreadPoolExecutor(max_workers=len(claims)) as pool:
            assert all(pool.map(claim, claims))

        assert len(_passes(batched, SOURCED)) == 1
        with priority_admission_vault.scoped_session() as session:
            assert {
                row.subject_key
                for row in _jobs(session)
                if row.state is JobState.QUEUED
            } == expected

    def test_refills_before_running_jobs_finish(self, batched, db_session):
        from app.modules.work.runner import _begin

        PROBE.items = _items(
            *(f"initial/{index}" for index in range(6)),
            priority=WorkPriority.INTERACTIVE,
        )
        assert run_pass(SOURCED).submitted == 6
        PROBE.items = _items(
            *(f"remaining/{index}" for index in range(4)),
            priority=WorkPriority.INTERACTIVE,
        )

        assert batched.run_one() is not None
        assert batched.run_one() is not None
        assert _passes(batched, SOURCED) == []
        pending = [row for row in _jobs(db_session) if row.state is JobState.QUEUED]
        for row in pending[:2]:
            batched.executions[
                execution_id(row.id, row.attempts, row.execution_epoch)
            ].status = EngineStatus.RUNNING
            assert _begin(row.id, row.attempts, row.execution_epoch)
        assert len(_passes(batched, SOURCED)) == 1
        assert batched.lane_depth(PROBE_LANE).queued == 2

        assert run_pass(SOURCED).submitted == 4
        assert batched.lane_depth(PROBE_LANE).queued == 6

    def test_sweep_recovers_a_lost_low_water_nudge(
        self, batched, db_session, make_job, monkeypatch
    ):
        from app.modules.work import submission
        from app.modules.work.runner import _begin

        row = make_job(kind=SOURCED, attempts=1)
        make_job(kind=SOURCED, attempts=1)
        job_id, epoch = row.id, row.execution_epoch
        PROBE.items = _items("pending", priority=WorkPriority.INTERACTIVE)

        def lost(*args, **kwargs):
            raise RuntimeError("engine refused reconcile pass")

        with monkeypatch.context() as patch:
            patch.setattr(submission, "queue_pass", lost)
            assert _begin(job_id, 1, epoch)
        assert _passes(batched, SOURCED) == []

        cursor = db_session.get(ReconcileCursor, SOURCED)
        assert cursor is not None and cursor.nudged_at is not None
        assert cursor.pass_queued_at is not None
        # After the grace interval the periodic pass replaces the lost submission.
        monkeypatch.setattr(
            submission, "utcnow", lambda: utcnow() + timedelta(minutes=10)
        )
        reconciler_module.tick()

        assert len(_passes(batched, SOURCED)) == 1
        assert run_pass(SOURCED).submitted >= 1
        assert any(row.subject_key == "pending" for row in _jobs(db_session))

    def test_interactive_reserve_keeps_a_prompt_source_discoverable(
        self, batched, db_session, make_job
    ):
        from dataclasses import replace

        prompt = replace(_definition(REQUESTED), source=_PrioritizedSource())
        batched.catalog.definitions[REQUESTED] = prompt
        for index in range(6):
            make_job(kind=SOURCED, subject=f"buffer/{index}", attempts=1)
        PROBE.items = _items("prompt", priority=WorkPriority.INTERACTIVE)

        assert run_pass(REQUESTED).submitted == 1
        assert [row.subject_key for row in _jobs(db_session, REQUESTED)] == ["prompt"]

    def test_unsubmitted_attempts_cannot_cover_an_arrival(self, batched, make_job):
        for index in range(3):
            make_job(kind=SOURCED, subject=f"unsubmitted/{index}")

        nudge(SOURCED, use_interactive_reserve=True)

        assert len(_passes(batched, SOURCED)) == 1

    def test_accepted_reserve_covers_an_arrival(self, batched, make_job):
        for index in range(3):
            make_job(kind=SOURCED, subject=f"accepted/{index}", attempts=1)

        nudge(SOURCED, use_interactive_reserve=True)

        assert _passes(batched, SOURCED) == []
