"""Submitting a Job's next attempt, and nudging the reconciler.

``submit`` hands the next attempt to the engine and records it only once the
engine accepted it, so a crash in between re-derives the same execution id.
``nudge`` is how hot paths ask for work: it stamps the dirty mark and enqueues
a reconcile pass unless one of at least its priority is already waiting. It
never raises into the caller, because the tick recovers a lost nudge.

The stamp is a write, and a transaction that records intent already is one:
``stamp`` and ``nudge_after_commit`` put the dirty mark in that transaction, so
a nudge costs no commit of its own. When this goes red, either a nudge can be
seen before the intent it announces, or every nudge is a second writer again.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app.core.config import settings
from app.core.time import utcnow
from app.db.models import JobKind, JobState, ReconcileCursor, WorkPriority
from app.modules.work import catalog as catalog_module
from app.modules.work import submission as submission_module
from app.modules.work.catalog import WorkCatalog
from app.modules.work.contracts import (
    Deduplicated,
    EngineStatus,
    JobOutcome,
    Partitioned,
    PassSubmission,
    SubmitOutcome,
)
from app.modules.work.jobs import jobs
from app.modules.work.submission import (
    execution_id,
    forget_queued_passes,
    nudge,
    nudge_after_commit,
    nudge_all,
    queue_stamped,
    stamp,
    submit,
)
from tests._statements import StatementLog
from tests.fakes.sqlite_work import sqlite_work


def _passes(engine, source: JobKind) -> list:
    return [
        execution
        for execution in engine.executions.values()
        if isinstance(execution.submission, PassSubmission)
        and execution.submission.source == source
    ]


def _cursor(session: Session, source: JobKind) -> ReconcileCursor:
    session.expire_all()
    cursor = session.get(ReconcileCursor, source)
    assert cursor is not None
    return cursor


@pytest.fixture
def commits(db_session: Session) -> Iterator[list[bool]]:
    """One entry per transaction the application database commits."""
    seen: list[bool] = []

    def record(_conn) -> None:
        seen.append(True)

    target = db_session.get_bind()
    event.listen(target, "commit", record)
    yield seen
    event.remove(target, "commit", record)


AT = datetime(2026, 1, 1, tzinfo=UTC)


class TestSubmit:
    @pytest.mark.parametrize(
        "outcome,fields", [("completed", {}), ("failed", {"error": "expected"})]
    )
    def test_terminal_execution_before_submit_returns_keeps_its_engine_result(
        self, work_engine, make_job, db_session, monkeypatch, outcome, fields
    ):
        from app.db.models import LaneName
        from app.modules.work.catalog import default_lanes
        from app.modules.work.contracts import (
            JobDefinition,
            JobSubmission,
            Step,
        )
        from app.runtime.engine.inline import InlineJobEngine

        def finish(ctx):
            ctx.finish(JobOutcome(outcome), **fields)

        catalog = WorkCatalog(
            [
                JobDefinition(
                    name=JobKind.SOURCES_SCAN,
                    lane=LaneName.MAINTENANCE,
                    steps=(Step("finish-before-ack", finish),),
                    label="Probe",
                )
            ],
            lanes=default_lanes(),
        )
        engine = InlineJobEngine(catalog)
        engine.launch(listen_lanes=None)
        catalog_module.bind(engine, catalog)
        job = make_job(kind=JobKind.SOURCES_SCAN)
        accepted = engine.submit
        cancellations = []
        cancel = engine.cancel

        def finish_before_ack(submission):
            result = accepted(submission)
            if isinstance(submission, JobSubmission):
                engine.drain()
            return result

        def record_cancel(execution):
            cancellations.append(execution)
            cancel(execution)

        monkeypatch.setattr(engine, "submit", finish_before_ack)
        monkeypatch.setattr(engine, "cancel", record_cancel)
        assert submit(job.id) is SubmitOutcome.ACCEPTED

        db_session.refresh(job)
        assert job.state.value == outcome
        assert job.attempts == 1
        assert job.submitted_epoch == job.execution_epoch
        execution = execution_id(job.id, 1, job.execution_epoch)
        assert engine.evidence([execution])[execution].status is EngineStatus.SUCCEEDED
        assert cancellations == []

    def test_an_accepted_submission_counts_as_the_next_attempt(
        self, work_engine, make_job, db_session: Session
    ) -> None:
        job = make_job(kind=JobKind.SOURCES_SCAN)

        outcome = submit(job.id)

        assert outcome is SubmitOutcome.ACCEPTED
        db_session.refresh(job)
        assert job.attempts == 1
        execution = work_engine.executions[execution_id(job.id, 1, job.execution_epoch)]
        assert execution.submission.routing == Deduplicated(
            f"sources.scan|{job.subject_key}"
        )

    def test_an_interrupted_job_is_queued_again_on_resubmission(
        self, work_engine, make_job, db_session: Session
    ) -> None:
        job = make_job(
            kind=JobKind.SOURCES_SCAN, state=JobState.INTERRUPTED, attempts=1
        )

        submit(job.id)

        db_session.refresh(job)
        assert (job.state, job.attempts) == (JobState.QUEUED, 2)

    @pytest.mark.parametrize(
        "state", [JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED]
    )
    def test_a_settled_job_has_nothing_to_submit(
        self, work_engine, make_job, state: JobState
    ) -> None:
        job = make_job(kind=JobKind.SOURCES_SCAN, state=state)

        assert submit(job.id) is None
        assert work_engine.executions == {}

    def test_a_missing_job_has_nothing_to_submit(self, work_engine) -> None:
        assert submit("no-such-job") is None

    def test_a_deduplicated_attempt_is_not_recorded(
        self, work_engine, make_job, db_session: Session, monkeypatch
    ) -> None:
        job = make_job(kind=JobKind.SOURCES_SCAN)
        monkeypatch.setattr(
            work_engine, "submit", lambda _submission: SubmitOutcome.DEDUPLICATED
        )

        assert submit(job.id) is SubmitOutcome.DEDUPLICATED
        db_session.refresh(job)
        assert job.attempts == 0

    def test_a_partitioned_lane_is_keyed_by_partition_not_dedupe(
        self, work_engine, make_job
    ) -> None:
        # Engines cannot deduplicate a partitioned queue; the active-subject
        # claim on the Job row is what keeps one delivery single-flight.
        job = make_job(
            kind=JobKind.NOTIFICATIONS_DELIVER, subject="channel/7/delivery/9"
        )

        submit(job.id)

        submission = work_engine.executions[
            execution_id(job.id, 1, job.execution_epoch)
        ].submission
        assert submission.routing == Partitioned("7")

    def test_retokened_backfill_cannot_submit_a_reserved_epoch(
        self, work_engine, make_job, make_user, make_model, make_file, db_session
    ):
        from app.db.models import Job
        from app.modules.derivatives.kinds import subject_key
        from app.modules.work import service

        actor = make_user()
        first_file = make_file(make_model(), filename="first.stl")
        reserved_epoch = "first-reserved-backfill"
        first = make_job(
            kind=JobKind.DERIVATIVES_MESH,
            subject=subject_key(first_file.id),
            owner=actor,
            priority=WorkPriority.BACKFILL,
            execution_epoch=reserved_epoch,
            backfill_admission_epoch=reserved_epoch,
        )
        first_id = first.id
        service.cancel(first_id, actor=actor)
        service.retry(first_id, actor=actor)
        db_session.expire_all()
        retokened = db_session.get(Job, first_id)
        assert retokened is not None
        assert retokened.execution_epoch != reserved_epoch
        second_file = make_file(make_model(), filename="second.stl")
        other_epoch = "second-reserved-backfill"
        second = make_job(
            kind=JobKind.DERIVATIVES_MESH,
            subject=subject_key(second_file.id),
            owner=actor,
            priority=WorkPriority.BACKFILL,
            execution_epoch=other_epoch,
            backfill_admission_epoch=other_epoch,
        )
        second_id = second.id
        assert (
            submit(second_id, reserved_backfill_epoch=other_epoch)
            is SubmitOutcome.ACCEPTED
        )

        outcome = submit(first_id, reserved_backfill_epoch=reserved_epoch)

        assert outcome is None
        db_session.expire_all()
        assert db_session.get(Job, first_id).attempts == 0
        assert db_session.get(Job, second_id).attempts == 1
        assert execution_id(second_id, 1, other_epoch) in work_engine.executions
        assert (
            execution_id(first_id, 1, retokened.execution_epoch)
            not in work_engine.executions
        )

    def test_unreserved_current_backfill_epoch_cannot_submit(
        self, work_engine, make_job, db_session
    ):
        job = make_job(kind=JobKind.SOURCES_SCAN, priority=WorkPriority.BACKFILL)
        job_id, current_epoch = job.id, job.execution_epoch

        outcome = submit(job_id, reserved_backfill_epoch=current_epoch)

        assert outcome is None
        db_session.refresh(job)
        assert job.execution_epoch == current_epoch
        assert job.backfill_admission_epoch is None
        assert job.attempts == 0
        assert job.submitted_epoch is None
        assert work_engine.executions == {}


def _settling(
    make_job, engine, *, kind=JobKind.SEARCH_PROJECT, outcome=JobOutcome.COMPLETED
):
    """The application has committed the outcome but the engine still owns the key."""
    old = make_job(kind=kind)
    assert submit(old.id) is SubmitOutcome.ACCEPTED
    wrapper = engine.executions[execution_id(old.id, 1, old.execution_epoch)]
    wrapper.status = EngineStatus.RUNNING
    if outcome is JobOutcome.FAILED:
        jobs.finish(old.id, outcome, error="expected")
    else:
        jobs.finish(old.id, outcome)
    current = make_job(kind=kind, subject=old.subject_key)
    return old, wrapper, current


class TestDedupeRecovery:
    @pytest.mark.parametrize(
        "kind,outcome",
        [
            (JobKind.SEARCH_PROJECT, JobOutcome.COMPLETED),
            (JobKind.ANALYTICS_PROJECT, JobOutcome.FAILED),
        ],
    )
    def test_lets_a_settled_execution_acknowledge_before_resubmitting(
        self, make_job, work_engine, db_session, kind, outcome
    ):
        old, wrapper, current = _settling(
            make_job, work_engine, kind=kind, outcome=outcome
        )

        db_session.refresh(old)
        assert submit(current.id, now=old.updated_at) is SubmitOutcome.DEDUPLICATED
        assert wrapper.status is EngineStatus.RUNNING
        db_session.refresh(current)
        assert current.attempts == 0
        assert current.submitted_epoch is None
        (wake,) = _passes(work_engine, kind)
        assert wake.status is EngineStatus.DELAYED

        wrapper.status = EngineStatus.SUCCEEDED
        work_engine.advance(settings.jobs_paced_discovery_seconds)
        assert work_engine.run_one() is wake
        db_session.refresh(old)
        db_session.refresh(current)
        assert old.state is outcome.state
        assert current.attempts == 1
        assert current.submitted_epoch == current.execution_epoch
        key = execution_id(current.id, 1, current.execution_epoch)
        assert work_engine.executions[key].status is EngineStatus.QUEUED

    def test_defers_stranded_settlement_to_the_executor_sweep(
        self, make_job, work_engine, db_session
    ):
        old, wrapper, current = _settling(make_job, work_engine)
        db_session.refresh(old)
        old.updated_at = utcnow() - timedelta(
            seconds=settings.jobs_executor_stale_seconds + 1
        )
        db_session.commit()

        assert submit(current.id) is SubmitOutcome.DEDUPLICATED
        assert wrapper.status is EngineStatus.RUNNING
        assert _passes(work_engine, current.kind) == []

    def test_releases_a_retired_attempt_without_cancelling_other_subjects(
        self, make_job, work_engine, db_session, monkeypatch
    ):
        _, unrelated, _ = _settling(make_job, work_engine, outcome=JobOutcome.CANCELLED)
        old, wrapper, current = _settling(make_job, work_engine)
        db_session.refresh(old)
        old.attempts = 2
        db_session.commit()
        # A burst of in-flight executions can put the holder past a bind batch.
        active = work_engine.active()
        burst = [
            replace(active[0], execution_id=f"other-{i}:epoch:1") for i in range(1000)
        ]
        monkeypatch.setattr(work_engine, "active", lambda: burst + active)

        with StatementLog().recording() as sql:
            assert submit(current.id) is SubmitOutcome.ACCEPTED
        assert wrapper.status is EngineStatus.CANCELLED
        assert unrelated.status is EngineStatus.RUNNING
        assert sql.max_bound_parameters < 999
        assert sql.count < 12

    def test_bounds_dedupe_recovery_independently_of_history(
        self, make_job, work_engine, db_session, monkeypatch
    ):
        active = work_engine.active

        def loaded_catalogue():
            (holder,) = active()
            return [holder] + [
                replace(holder, execution_id=f"busy-{i}:epoch:1") for i in range(24)
            ]

        monkeypatch.setattr(work_engine, "active", loaded_catalogue)

        def recover(history):
            _, wrapper, current = _settling(
                make_job, work_engine, outcome=JobOutcome.CANCELLED
            )
            for _ in range(history):
                make_job(
                    kind=current.kind,
                    subject=current.subject_key,
                    state=JobState.COMPLETED,
                )
            job_id = current.id
            with StatementLog().recording() as sql, sqlite_work(db_session) as work:
                assert submit(job_id) is SubmitOutcome.ACCEPTED
            assert wrapper.status is EngineStatus.CANCELLED
            return sql, work

        small_sql, small = recover(0)
        work_engine.reset()
        large_sql, large = recover(150)
        assert large_sql.count == small_sql.count
        assert large_sql.max_bound_parameters == small_sql.max_bound_parameters
        assert large.instructions <= max(1000, small.instructions * 2)


class TestNudge:
    def test_a_nudge_queues_a_pass_of_a_dirty_source(
        self, work_engine, db_session: Session
    ) -> None:
        nudge(JobKind.SOURCES_SCAN)

        cursor = _cursor(db_session, JobKind.SOURCES_SCAN)
        assert cursor.nudged_at is not None
        assert cursor.pass_queued_at is not None
        (queued,) = _passes(work_engine, JobKind.SOURCES_SCAN)
        assert queued.submission.priority is WorkPriority.INTERACTIVE

    @pytest.mark.parametrize("priority", list(WorkPriority))
    def test_a_nudge_marks_a_running_pass_dirty_without_queuing_another(
        self, work_engine, db_session: Session, priority
    ) -> None:
        started = datetime(2026, 1, 1, tzinfo=UTC)
        nudge(JobKind.SOURCES_SCAN, now=started)
        cursor = _cursor(db_session, JobKind.SOURCES_SCAN)
        cursor.holder = "active-executor"
        cursor.holder_expires_at = started + timedelta(minutes=1)
        cursor.pass_queued_at = None
        cursor.pass_priority = None
        db_session.commit()

        arrived = started + timedelta(seconds=1)
        nudge(JobKind.SOURCES_SCAN, now=arrived, priority=priority)

        cursor = _cursor(db_session, JobKind.SOURCES_SCAN)
        assert cursor.nudged_at == arrived.replace(tzinfo=None)
        assert cursor.holder == "active-executor"
        assert cursor.pass_queued_at is None
        assert len(_passes(work_engine, JobKind.SOURCES_SCAN)) == 1

    @pytest.mark.parametrize(
        ("holder", "remaining_seconds"),
        [(None, None), ("expired-executor", -1), ("expired-executor", 0)],
    )
    def test_a_nudge_after_owner_release_queues_a_pass(
        self, work_engine, db_session: Session, holder, remaining_seconds
    ) -> None:
        now = datetime(2026, 1, 1, tzinfo=UTC)
        nudge(JobKind.SOURCES_SCAN, now=now - timedelta(seconds=1))
        cursor = _cursor(db_session, JobKind.SOURCES_SCAN)
        cursor.holder = holder
        cursor.holder_expires_at = (
            None
            if remaining_seconds is None
            else now + timedelta(seconds=remaining_seconds)
        )
        cursor.pass_queued_at = None
        cursor.pass_priority = None
        db_session.commit()

        nudge(JobKind.SOURCES_SCAN, now=now)

        assert len(_passes(work_engine, JobKind.SOURCES_SCAN)) == 2
        cursor = _cursor(db_session, JobKind.SOURCES_SCAN)
        assert cursor.pass_queued_at == now.replace(tzinfo=None)

    @pytest.mark.parametrize("delay", [None, 0, -1])
    def test_rejects_deduplication_for_immediate_passes(self, delay):
        with pytest.raises(ValueError, match="immediate_pass_cannot_be_deduplicated"):
            PassSubmission(
                execution_id="immediate",
                source=JobKind.ANALYTICS_TELEMETRY,
                priority=WorkPriority.INTERACTIVE,
                delay_seconds=delay,
                routing=Deduplicated("calendar-at-noon"),
            )

    def test_one_live_alarm_per_scheduled_occurrence(self, work_engine):
        source = JobKind.ANALYTICS_TELEMETRY
        now = datetime(2026, 1, 1, tzinfo=UTC)
        nudge(source, now=now, delay=30)
        nudge(source, now=now + timedelta(milliseconds=610), delay=29.39)

        assert len(_passes(work_engine, source)) == 1

        # A cancelled timer must not prevent a replacement for the same slot.
        work_engine.cancel(_passes(work_engine, source)[0].submission.execution_id)
        nudge(source, now=now, delay=30)
        assert [x.status for x in _passes(work_engine, source)] == [
            EngineStatus.CANCELLED,
            EngineStatus.DELAYED,
        ]

    def test_preserves_independent_wakeups(self, work_engine):
        source = JobKind.ANALYTICS_TELEMETRY
        now = datetime(2026, 1, 1, tzinfo=UTC)
        nudge(source, now=now, delay=5)
        nudge(source, now=now, delay=30)
        nudge(source, now=now, delay=5, priority=WorkPriority.BACKFILL)
        nudge(JobKind.SEARCH_REPAIR, now=now, delay=5)
        nudge(source, now=now)
        assert [p.submission.delay_seconds for p in _passes(work_engine, source)] == [
            5,
            30,
            5,
            None,
        ]
        assert len(_passes(work_engine, JobKind.SEARCH_REPAIR)) == 1

    def test_a_delayed_nudge_keeps_its_wakeup_while_a_pass_is_running(
        self, work_engine, db_session: Session
    ) -> None:
        now = datetime(2026, 1, 1, tzinfo=UTC)
        nudge(JobKind.SOURCES_SCAN, now=now)
        cursor = _cursor(db_session, JobKind.SOURCES_SCAN)
        cursor.holder = "active-executor"
        cursor.holder_expires_at = now + timedelta(minutes=1)
        db_session.commit()

        nudge(JobKind.SOURCES_SCAN, now=now + timedelta(seconds=1), delay=45)

        passes = _passes(work_engine, JobKind.SOURCES_SCAN)
        assert len(passes) == 2
        assert passes[-1].submission.delay_seconds == 45
        assert _cursor(db_session, JobKind.SOURCES_SCAN).nudged_at == now.replace(
            tzinfo=None
        )

    def test_a_second_nudge_rides_on_the_queued_pass(self, work_engine) -> None:
        nudge(JobKind.SOURCES_SCAN)
        nudge(JobKind.SOURCES_SCAN)

        assert len(_passes(work_engine, JobKind.SOURCES_SCAN)) == 1

    def test_a_backfill_nudge_rides_on_any_queued_pass(self, work_engine) -> None:
        nudge(JobKind.SOURCES_SCAN)
        nudge(JobKind.SOURCES_SCAN, priority=WorkPriority.BACKFILL)

        assert len(_passes(work_engine, JobKind.SOURCES_SCAN)) == 1

    def test_an_interactive_nudge_does_not_wait_behind_a_backfill_pass(
        self, work_engine
    ) -> None:
        # Regression: an upload just after startup waited behind the startup
        # sweep's backfill pass for the same source.
        nudge(JobKind.SOURCES_SCAN, priority=WorkPriority.BACKFILL)

        nudge(JobKind.SOURCES_SCAN)

        priorities = sorted(
            execution.submission.priority.value
            for execution in _passes(work_engine, JobKind.SOURCES_SCAN)
        )
        assert priorities == ["backfill", "interactive"]

    def test_a_pass_queued_longer_than_the_grace_is_presumed_lost(
        self, work_engine, db_session: Session
    ) -> None:
        db_session.add(
            ReconcileCursor(
                source=JobKind.SOURCES_SCAN,
                pass_queued_at=utcnow()
                - timedelta(seconds=settings.jobs_submit_grace_seconds + 1),
                pass_priority=WorkPriority.INTERACTIVE,
            )
        )
        db_session.commit()

        nudge(JobKind.SOURCES_SCAN)

        assert len(_passes(work_engine, JobKind.SOURCES_SCAN)) == 1

    def test_a_delayed_nudge_leaves_the_dirty_mark_alone(
        self, work_engine, db_session: Session
    ) -> None:
        nudge(JobKind.SOURCES_SCAN, delay=45)

        # The work it waits for is not due yet: nothing is marked dirty.
        assert db_session.get(ReconcileCursor, JobKind.SOURCES_SCAN) is None
        (delayed,) = _passes(work_engine, JobKind.SOURCES_SCAN)
        assert delayed.submission.delay_seconds == 45

    def test_does_nothing_without_a_bound_engine(
        self, work_engine, db_session: Session
    ) -> None:
        catalog_module.bind(None, None)

        nudge(JobKind.SOURCES_SCAN)

        assert db_session.exec(select(ReconcileCursor)).all() == []

    def test_an_unknown_source_never_raises_into_the_caller(
        self, work_engine, db_session: Session
    ) -> None:
        catalog_module.bind(work_engine, WorkCatalog())

        nudge(JobKind.SOURCES_SCAN)

        assert db_session.exec(select(ReconcileCursor)).all() == []

    def test_an_engine_that_refuses_never_raises_into_the_caller(
        self, work_engine, monkeypatch
    ) -> None:
        def refuse(_submission):
            raise RuntimeError("engine down")

        monkeypatch.setattr(work_engine, "submit", refuse)

        nudge(JobKind.SOURCES_SCAN)


class TestStamp:
    def test_asks_for_a_pass_of_a_source_nobody_is_working_on(
        self, work_engine, db_session: Session
    ) -> None:
        needed = stamp(db_session, JobKind.SOURCES_SCAN, now=AT)
        db_session.commit()

        cursor = _cursor(db_session, JobKind.SOURCES_SCAN)
        assert (
            needed,
            cursor.nudged_at,
            cursor.pass_queued_at,
            cursor.pass_priority,
        ) == (
            True,
            AT.replace(tzinfo=None),
            AT.replace(tzinfo=None),
            WorkPriority.INTERACTIVE,
        )

    def test_queues_nothing_itself(self, work_engine, db_session: Session) -> None:
        stamp(db_session, JobKind.SOURCES_SCAN, now=AT)
        db_session.commit()

        assert _passes(work_engine, JobKind.SOURCES_SCAN) == []

    def test_a_queued_pass_covers_the_next_stamp(
        self, work_engine, db_session: Session
    ) -> None:
        stamp(db_session, JobKind.SOURCES_SCAN, now=AT)

        needed = stamp(db_session, JobKind.SOURCES_SCAN, now=AT + timedelta(seconds=1))
        db_session.commit()

        cursor = _cursor(db_session, JobKind.SOURCES_SCAN)
        assert (needed, cursor.nudged_at, cursor.pass_queued_at) == (
            False,
            (AT + timedelta(seconds=1)).replace(tzinfo=None),
            AT.replace(tzinfo=None),
        )

    @pytest.mark.parametrize(
        ("queued_priority", "priority"),
        [
            (WorkPriority.INTERACTIVE, WorkPriority.INTERACTIVE),
            (WorkPriority.INTERACTIVE, WorkPriority.BACKFILL),
            (WorkPriority.BACKFILL, WorkPriority.BACKFILL),
        ],
    )
    def test_a_covered_nudge_takes_one_statement(
        self, db_session: Session, sql_statements, queued_priority, priority
    ) -> None:
        source = JobKind.SOURCES_SCAN
        stamp(db_session, source, now=AT, priority=queued_priority)
        db_session.commit()
        later = AT + timedelta(seconds=1)

        with sql_statements.recording():
            needed = stamp(db_session, source, now=later, priority=priority)
        db_session.commit()

        cursor = _cursor(db_session, source)
        assert (needed, sql_statements.count) == (False, 1)
        assert (cursor.nudged_at, cursor.pass_queued_at, cursor.pass_priority) == (
            later.replace(tzinfo=None),
            AT.replace(tzinfo=None),
            queued_priority,
        )

    def test_a_queue_stamp_at_the_grace_boundary_no_longer_covers(
        self, db_session: Session
    ) -> None:
        source = JobKind.SOURCES_SCAN
        stamp(db_session, source, now=AT)
        db_session.commit()
        expires = AT + timedelta(seconds=settings.jobs_submit_grace_seconds)

        assert stamp(db_session, source, now=expires) is True
        db_session.commit()

        assert _cursor(db_session, source).pass_queued_at == expires.replace(
            tzinfo=None
        )

    def test_rollback_preserves_the_prior_mark_for_a_covered_pass(
        self, db_session: Session
    ) -> None:
        source = JobKind.SOURCES_SCAN
        stamp(db_session, source, now=AT)
        db_session.commit()

        assert stamp(db_session, source, now=AT + timedelta(seconds=1)) is False
        db_session.rollback()

        cursor = _cursor(db_session, source)
        assert cursor.nudged_at == cursor.pass_queued_at == AT.replace(tzinfo=None)

    def test_a_backfill_pass_does_not_cover_an_interactive_stamp(
        self, work_engine, db_session: Session
    ) -> None:
        stamp(db_session, JobKind.SOURCES_SCAN, now=AT, priority=WorkPriority.BACKFILL)

        needed = stamp(db_session, JobKind.SOURCES_SCAN, now=AT)
        db_session.commit()

        assert (needed, _cursor(db_session, JobKind.SOURCES_SCAN).pass_priority) == (
            True,
            WorkPriority.INTERACTIVE,
        )

    def test_marks_a_running_pass_dirty_without_asking_for_another(
        self, work_engine, db_session: Session, sql_statements
    ) -> None:
        db_session.add(
            ReconcileCursor(
                source=JobKind.SOURCES_SCAN,
                holder="active-executor",
                holder_expires_at=AT + timedelta(minutes=1),
            )
        )
        db_session.commit()

        with sql_statements.recording():
            needed = stamp(db_session, JobKind.SOURCES_SCAN, now=AT)
        db_session.commit()

        cursor = _cursor(db_session, JobKind.SOURCES_SCAN)
        assert (
            needed,
            cursor.nudged_at,
            cursor.pass_queued_at,
            sql_statements.count,
        ) == (
            False,
            AT.replace(tzinfo=None),
            None,
            1,
        )

    def test_a_rolled_back_caller_leaves_no_mark(
        self, work_engine, db_session: Session
    ) -> None:
        stamp(db_session, JobKind.SOURCES_SCAN, now=AT)

        db_session.rollback()

        assert db_session.exec(select(ReconcileCursor)).all() == []

    def test_commits_nothing_itself(
        self, work_engine, db_session: Session, commits: list[bool]
    ) -> None:
        stamp(db_session, JobKind.SOURCES_SCAN, now=AT)

        assert commits == []


class TestQueueStamped:
    def test_queues_one_pass_per_source(self, work_engine) -> None:
        queue_stamped([JobKind.SOURCES_SCAN, JobKind.INGESTION_UPLOAD])

        assert (
            len(_passes(work_engine, JobKind.SOURCES_SCAN)),
            len(_passes(work_engine, JobKind.INGESTION_UPLOAD)),
        ) == (1, 1)

    def test_an_engine_that_refuses_never_raises_into_the_caller(
        self, work_engine, monkeypatch, caplog
    ) -> None:
        def refuse(_submission):
            raise RuntimeError("engine down")

        monkeypatch.setattr(work_engine, "submit", refuse)

        queue_stamped([JobKind.SOURCES_SCAN])

        assert "reconciler nudge failed" in caplog.text


class TestNudgeAfterCommit:
    def test_nudges_once_the_transaction_commits(
        self, work_engine, db_session: Session
    ) -> None:
        nudge_after_commit(db_session, JobKind.SOURCES_SCAN)
        assert _passes(work_engine, JobKind.SOURCES_SCAN) == []

        db_session.commit()

        assert len(_passes(work_engine, JobKind.SOURCES_SCAN)) == 1

    def test_marks_the_source_dirty_in_the_callers_own_commit(
        self, work_engine, db_session: Session, commits: list[bool]
    ) -> None:
        nudge_after_commit(db_session, JobKind.SOURCES_SCAN)

        db_session.commit()

        assert (
            len(commits),
            _cursor(db_session, JobKind.SOURCES_SCAN).nudged_at is not None,
        ) == (1, True)

    def test_a_rolled_back_transaction_leaves_no_mark(
        self, work_engine, db_session: Session
    ) -> None:
        nudge_after_commit(db_session, JobKind.SOURCES_SCAN)

        db_session.rollback()

        assert db_session.exec(select(ReconcileCursor)).all() == []

    def test_a_mark_that_cannot_be_written_never_fails_the_commit(
        self, work_engine, db_session: Session, monkeypatch, make_user
    ) -> None:
        def refuse(*_args, **_kwargs):
            raise RuntimeError("cursor unavailable")

        owner = make_user("stamp-refused")
        monkeypatch.setattr(submission_module, "stamp", refuse)
        owner.email = "stamp-refused@example.test"
        db_session.add(owner)
        nudge_after_commit(db_session, JobKind.SOURCES_SCAN)

        db_session.commit()

        db_session.refresh(owner)
        assert owner.email == "stamp-refused@example.test"

    def test_a_mark_that_could_not_be_written_is_nudged_after_the_commit(
        self, work_engine, db_session: Session, monkeypatch
    ) -> None:
        written = stamp
        calls: list[JobKind] = []

        def refuse_once(session, source, **kwargs):
            calls.append(source)
            if len(calls) == 1:
                raise RuntimeError("cursor unavailable")
            return written(session, source, **kwargs)

        monkeypatch.setattr(submission_module, "stamp", refuse_once)
        nudge_after_commit(db_session, JobKind.SOURCES_SCAN)

        db_session.commit()

        assert len(_passes(work_engine, JobKind.SOURCES_SCAN)) == 1

    def test_a_rolled_back_transaction_nudges_nothing(
        self, work_engine, db_session: Session
    ) -> None:
        nudge_after_commit(db_session, JobKind.SOURCES_SCAN)

        db_session.rollback()

        assert _passes(work_engine, JobKind.SOURCES_SCAN) == []

    def test_many_records_in_one_transaction_nudge_once(
        self, work_engine, db_session: Session
    ) -> None:
        # A bulk edit records hundreds of changes; its nudge is still one.
        for _ in range(3):
            nudge_after_commit(db_session, JobKind.SOURCES_SCAN)

        db_session.commit()

        assert len(_passes(work_engine, JobKind.SOURCES_SCAN)) == 1

    def test_a_released_savepoint_waits_for_the_real_commit(
        self, work_engine, db_session: Session
    ) -> None:
        # SQLAlchemy reports a savepoint's release as a commit. Nudging there
        # writes the cursor on a second connection while this transaction
        # still holds SQLite's write lock: the nudge waits on its own caller.
        nudge_after_commit(db_session, JobKind.SOURCES_SCAN)
        with db_session.begin_nested():
            pass
        assert _passes(work_engine, JobKind.SOURCES_SCAN) == []

        db_session.commit()

        assert len(_passes(work_engine, JobKind.SOURCES_SCAN)) == 1

    def test_a_rolled_back_savepoint_keeps_the_outer_nudge(
        self, work_engine, db_session: Session
    ) -> None:
        nudge_after_commit(db_session, JobKind.SOURCES_SCAN)
        nested = db_session.begin_nested()
        nested.rollback()

        db_session.commit()

        assert len(_passes(work_engine, JobKind.SOURCES_SCAN)) == 1

    def test_the_next_transaction_nudges_again(
        self, work_engine, db_session: Session
    ) -> None:
        nudge_after_commit(db_session, JobKind.SOURCES_SCAN)
        db_session.commit()
        work_engine.drain()

        nudge_after_commit(db_session, JobKind.SOURCES_SCAN)
        db_session.commit()

        assert len(_passes(work_engine, JobKind.SOURCES_SCAN)) == 2


class TestNudgeAll:
    def test_nudges_every_definition_with_a_source_as_backfill(
        self, work_engine
    ) -> None:
        sourced = {
            name
            for name, definition in work_engine.catalog.definitions.items()
            if definition.source is not None
        }

        nudge_all()

        submitted = {
            execution.submission.source: execution.submission.priority
            for execution in work_engine.executions.values()
        }
        assert (set(submitted), set(submitted.values())) == (
            sourced,
            {WorkPriority.BACKFILL},
        )

    def test_nudges_requested_work_while_one_of_its_jobs_is_active(
        self, work_engine, make_job
    ) -> None:
        requested = _requested(work_engine)
        make_job(kind=requested)

        nudge_all()

        assert len(_passes(work_engine, requested)) == 1

    def test_skips_requested_work_with_no_active_job(
        self, work_engine, make_job
    ) -> None:
        # Its pass could only repair its own Jobs; there are none to repair.
        requested = _requested(work_engine)
        make_job(kind=requested, state=JobState.COMPLETED)

        nudge_all()

        assert _passes(work_engine, requested) == []


def _requested(engine) -> JobKind:
    """A definition with no source: its work only ever comes from requests."""
    return min(
        name
        for name, definition in engine.catalog.definitions.items()
        if definition.source is None
    )


class TestForgetQueuedPasses:
    def test_clears_only_the_marks_that_are_set(self, db_session: Session) -> None:
        db_session.add(
            ReconcileCursor(
                source=JobKind.SOURCES_SCAN,
                pass_queued_at=utcnow() - timedelta(seconds=5),
                pass_priority=WorkPriority.BACKFILL,
            )
        )
        db_session.add(ReconcileCursor(source=JobKind.STORAGE_MIGRATE))
        db_session.commit()

        assert forget_queued_passes() == 1

        db_session.expire_all()
        assert all(
            (row.pass_queued_at, row.pass_priority) == (None, None)
            for row in db_session.exec(select(ReconcileCursor)).all()
        )


def _mark(session: Session, source: JobKind) -> datetime | None:
    session.expire_all()
    cursor = session.get(ReconcileCursor, source)
    return None if cursor is None else cursor.nudged_at


class TestHeldForAdditions:
    """Work held back by additions is not nudged per change while one is active.

    A per-change pass would compete with the import's own writes. Paced work
    looks again on its own, and the last addition to settle stamps every held
    definition in the transaction that ends it, so nothing is lost.
    """

    def test_a_nudge_skips_paced_work_during_an_active_addition(
        self, additions_engine, make_job, db_session: Session
    ) -> None:
        from .conftest import ADDING, PACED

        make_job(kind=ADDING, state=JobState.RUNNING, attempts=1)

        nudge_after_commit(db_session, PACED)
        db_session.commit()

        assert (_passes(additions_engine, PACED), _mark(db_session, PACED)) == (
            [],
            None,
        )

    def test_a_nudge_skips_work_waiting_for_an_active_addition(
        self, additions_engine, make_job, db_session: Session
    ) -> None:
        from .conftest import ADDING, WAITING

        make_job(kind=ADDING, state=JobState.RUNNING, attempts=1)

        nudge(WAITING)

        assert (_passes(additions_engine, WAITING), _mark(db_session, WAITING)) == (
            [],
            None,
        )

    def test_a_nudge_after_commit_skips_work_waiting_for_an_active_addition(
        self, additions_engine, make_job, db_session: Session
    ) -> None:
        from .conftest import ADDING, WAITING

        make_job(kind=ADDING, state=JobState.RUNNING, attempts=1)

        nudge_after_commit(db_session, WAITING)
        db_session.commit()

        assert (_passes(additions_engine, WAITING), _mark(db_session, WAITING)) == (
            [],
            None,
        )

    def test_work_that_does_not_wait_is_nudged_meanwhile(
        self, additions_engine, make_job, db_session: Session
    ) -> None:
        from .conftest import ADDING, EAGER

        make_job(kind=ADDING, state=JobState.RUNNING, attempts=1)

        nudge_after_commit(db_session, EAGER)
        db_session.commit()

        assert len(_passes(additions_engine, EAGER)) == 1
        assert _mark(db_session, EAGER) is not None

    def test_waiting_work_is_nudged_once_no_addition_is_active(
        self, additions_engine, make_job, db_session: Session
    ) -> None:
        from .conftest import ADDING, WAITING

        make_job(kind=ADDING, state=JobState.COMPLETED)

        nudge(WAITING)

        assert len(_passes(additions_engine, WAITING)) == 1
        assert _mark(db_session, WAITING) is not None
