"""The restore hold covers every queued job and ends only with an operator.

`hold_all` runs once, on a database nobody is using yet, so what it misses is
printed. `release` is the only way out: it lifts one job's restore hold, records
who did it, and leaves any other reason to wait alone.
"""

from __future__ import annotations

import pytest
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import (
    FeedHoldReason,
    File,
    PrintJob,
    PrintJobState,
    RestoreHoldReason,
    SpoolReservationPlan,
    StockReason,
    User,
)
from app.modules.printing import restored_jobs
from app.modules.printing.jobs import DispatchSource
from tests.factories import a_gcode_artifact, build_print_job, build_user


@pytest.fixture
def artifact(db_session: Session) -> File:
    return a_gcode_artifact(db_session, "Restored cube")


@pytest.fixture
def operator(db_session: Session) -> User:
    return build_user(db_session, "restore-operator")


def _offered(session: Session) -> bool:
    return bool(DispatchSource().pending(session, now=utcnow(), limit=1))


class TestHoldAll:
    def test_holds_a_deleted_job_that_could_come_back(
        self, db_session: Session, artifact: File
    ) -> None:
        job = build_print_job(db_session, artifact, deleted_at=utcnow())

        restored_jobs.hold_all(db_session)

        db_session.refresh(job)
        assert job.hold_reason is RestoreHoldReason.RESTORED

    def test_settles_an_upload_that_never_reached_a_printer(
        self, db_session: Session, artifact: File
    ) -> None:
        job = build_print_job(db_session, artifact, state=PrintJobState.UPLOADING)

        restored_jobs.hold_all(db_session)

        db_session.refresh(job)
        assert (job.state, job.retryable) == (PrintJobState.FAILED, False)

    def test_remembers_the_hold_it_replaces_when_repeated(
        self, db_session: Session, artifact: File, operator: User
    ) -> None:
        job = build_print_job(db_session, artifact, hold_reason=FeedHoldReason.REQUIRED)

        restored_jobs.hold_all(db_session)
        restored_jobs.hold_all(db_session)

        db_session.refresh(job)
        assert job.hold_reason is RestoreHoldReason.RESTORED
        assert restored_jobs.release(db_session, job, operator)
        db_session.refresh(job)
        assert job.hold_reason is FeedHoldReason.REQUIRED
        assert not _offered(db_session)


class TestRelease:
    def test_offers_the_job_to_the_dispatcher(
        self, db_session: Session, artifact: File, operator: User
    ) -> None:
        job = build_print_job(
            db_session, artifact, hold_reason=RestoreHoldReason.RESTORED
        )

        assert restored_jobs.release(db_session, job, operator)

        db_session.refresh(job)
        assert job.hold_reason is None
        assert job.operator_decided_by == operator.id
        assert job.operator_decided_at is not None
        assert _offered(db_session)

    @pytest.mark.parametrize(
        "values",
        [
            {"hold_reason": None},
            {"hold_reason": FeedHoldReason.SLOT_EMPTY},
            {
                "hold_reason": RestoreHoldReason.RESTORED,
                "state": PrintJobState.CANCELLED,
            },
            {"hold_reason": RestoreHoldReason.RESTORED, "deleted_at": utcnow()},
        ],
        ids=["not_held", "feed_hold", "cancelled", "deleted"],
    )
    def test_refuses_a_job_the_restore_does_not_hold(
        self,
        db_session: Session,
        artifact: File,
        operator: User,
        values: dict[str, object],
    ) -> None:
        job = build_print_job(db_session, artifact, **values)

        assert not restored_jobs.release(db_session, job, operator)

        db_session.refresh(job)
        assert job.hold_reason is values["hold_reason"]

    def test_leaves_a_stock_hold_in_place(
        self, db_session: Session, artifact: File, operator: User
    ) -> None:
        job = build_print_job(
            db_session, artifact, hold_reason=RestoreHoldReason.RESTORED
        )
        assert job.id is not None
        db_session.add(
            SpoolReservationPlan(
                job_id=job.id, identities={}, hold_reason=StockReason.SHORTAGE
            )
        )
        db_session.commit()

        assert restored_jobs.release(db_session, job, operator)

        assert db_session.get_one(PrintJob, job.id).hold_reason is None
        assert not _offered(db_session)
