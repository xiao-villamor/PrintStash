"""Cooldown reads count only eligible finishes without scanning expired history.

A wrong count can stall a subject or let it spin on every discovery pass.
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlmodel import Session

from app.core.config import _overlay, settings
from app.core.time import utcnow
from app.db.models import JobKind, JobState
from app.modules.work.reconciler import _recently_finished
from tests._statements import StatementLog
from tests.factories.ops import build_job_history
from tests.fakes.sqlite_work import sqlite_work

KIND = JobKind.DERIVATIVES_GCODE
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


class TestRecentlyFinished:
    def test_returns_the_latest_finish_of_a_qualifying_burst(
        self, db_session: Session, make_job, monkeypatch
    ) -> None:
        monkeypatch.setitem(_overlay, "jobs_resubmit_burst", 3)
        latest = NOW - timedelta(seconds=1)
        earlier = NOW - timedelta(seconds=2)
        make_job(kind=KIND, subject="loop", state=JobState.FAILED, updated_at=latest)
        make_job(
            kind=KIND, subject="loop", state=JobState.COMPLETED, updated_at=earlier
        )
        make_job(
            kind=KIND, subject="loop", state=JobState.CANCELLED, updated_at=earlier
        )
        make_job(kind=KIND, subject="other", state=JobState.FAILED, updated_at=NOW)

        finished = _recently_finished(
            db_session, KIND, ["loop", "other", "other"], now=NOW
        )

        assert finished == {"loop": latest}

    @pytest.mark.parametrize(
        "overrides",
        [
            pytest.param({"state": JobState.QUEUED}, id="queued"),
            pytest.param({"state": JobState.RUNNING}, id="running"),
            pytest.param({"state": JobState.INTERRUPTED}, id="interrupted"),
            pytest.param({"kind": JobKind.DERIVATIVES_TOOLPATH}, id="other-definition"),
            pytest.param({"finished": False}, id="no-finish"),
            pytest.param(
                {"status_json": '{"error":"derivative_group_disabled"}'},
                id="disabled",
            ),
        ],
    )
    def test_excludes_ineligible_finishes_from_the_burst(
        self, db_session: Session, make_job, monkeypatch, overrides
    ) -> None:
        monkeypatch.setitem(_overlay, "jobs_resubmit_burst", 1)
        job = dict(kind=KIND, state=JobState.CANCELLED, finished=True)
        make_job(subject="loop", updated_at=NOW, **(job | overrides))

        finished = _recently_finished(db_session, KIND, ["loop"], now=NOW)

        assert finished == {}

    @pytest.mark.parametrize("window", [30, 3600])
    def test_counts_only_finishes_strictly_inside_the_window(
        self, db_session: Session, make_job, monkeypatch, window: int
    ) -> None:
        monkeypatch.setitem(_overlay, "jobs_resubmit_burst", 1)
        monkeypatch.setitem(_overlay, "jobs_resubmit_cooldown_seconds", window)
        cutoff = NOW - timedelta(seconds=window)
        inside = cutoff + timedelta(microseconds=1)
        outside = cutoff - timedelta(microseconds=1)
        make_job(kind=KIND, subject="old", state=JobState.FAILED, updated_at=outside)
        make_job(kind=KIND, subject="edge", state=JobState.FAILED, updated_at=cutoff)
        make_job(kind=KIND, subject="new", state=JobState.FAILED, updated_at=inside)
        make_job(kind=KIND, subject="unasked", state=JobState.FAILED, updated_at=NOW)

        finished = _recently_finished(db_session, KIND, ["old", "edge", "new"], now=NOW)

        assert finished == {"new": inside}

    def test_bounds_work_during_a_burst_of_unrelated_finishes(
        self, db_session: Session, make_job, no_planner_statistics, monkeypatch
    ) -> None:
        monkeypatch.setitem(_overlay, "jobs_resubmit_burst", 1)
        now = utcnow()
        subjects = ["a", "b", "c", "d", "e"]
        for subject in subjects:
            make_job(
                kind=KIND, subject=subject, state=JobState.COMPLETED, updated_at=now
            )

        def measure(count: int) -> int:
            build_job_history(
                db_session,
                count=count,
                kind=JobKind.DERIVATIVES_TOOLPATH,
                subject="other",
            )
            with sqlite_work(db_session) as work:
                finished = _recently_finished(db_session, KIND, subjects, now=utcnow())
            assert finished == dict.fromkeys(subjects, now)
            return work.instructions

        small = measure(200)
        large = measure(1800)
        assert large <= small + 500

    @pytest.mark.parametrize(
        "subject",
        [pytest.param("a", id="same-subject"), pytest.param("other", id="unrelated")],
    )
    def test_bounds_cooldown_work_with_expired_history(
        self, db_session: Session, subject: str
    ) -> None:
        subjects = ["a", "b", "c", "d", "e"]

        def measure():
            after_expiry = utcnow() + timedelta(
                seconds=settings.jobs_resubmit_cooldown_seconds + 1
            )
            with StatementLog().recording() as sql, sqlite_work(db_session) as work:
                finished = _recently_finished(
                    db_session, KIND, subjects, now=after_expiry
                )
            assert finished == {}
            return sql, work

        build_job_history(db_session, count=100, kind=KIND, subject=subject)
        small_sql, small = measure()
        build_job_history(db_session, count=900, kind=KIND, subject=subject)
        large_sql, large = measure()

        assert large_sql.count == small_sql.count == 2
        assert large_sql.max_bound_parameters == small_sql.max_bound_parameters
        assert large.instructions <= max(1000, small.instructions * 2)
