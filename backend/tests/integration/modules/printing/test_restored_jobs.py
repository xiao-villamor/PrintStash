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
    PrinterDispatchLease,
    PrintJob,
    PrintJobState,
    RestoreHoldReason,
    SpoolReservationPlan,
    StockReason,
    User,
)
from app.modules.printing import fleet, restored_jobs
from app.modules.printing.jobs import DispatchSource
from tests.factories import a_gcode_artifact, build_print_job, build_printer, build_user


@pytest.fixture
def artifact(db_session: Session) -> File:
    return a_gcode_artifact(db_session, "Restored cube")


@pytest.fixture
def operator(db_session: Session) -> User:
    return build_user(db_session, "restore-operator")


def _offered(session: Session) -> bool:
    return bool(DispatchSource().pending(session, now=utcnow(), limit=1))


def _reserved(session: Session) -> frozenset[int]:
    return fleet.build_routing_snapshot(session).dispatching_printer_ids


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

    @pytest.mark.parametrize(
        "state",
        [PrintJobState.STARTED, PrintJobState.PRINTING, PrintJobState.PAUSED],
    )
    def test_reserves_the_printer_of_an_unfinished_print(
        self, db_session: Session, artifact: File, operator: User, state: PrintJobState
    ) -> None:
        printer = build_printer(db_session)
        unfinished = build_print_job(db_session, artifact, printer=printer, state=state)
        assert printer.id is not None and unfinished.id is not None
        assert printer.id not in _reserved(db_session)

        restored_jobs.hold_all(db_session)
        restored_jobs.hold_all(db_session)

        assert printer.id in _reserved(db_session)
        fleet.resolve_active_job(db_session, unfinished.id, "failed", operator)
        assert printer.id not in _reserved(db_session)

    @pytest.mark.parametrize(
        ("state", "deleted"),
        [
            (PrintJobState.QUEUED, False),
            (PrintJobState.COMPLETED, False),
            (PrintJobState.PRINTING, True),
        ],
        ids=["queued", "finished", "deleted"],
    )
    def test_reserves_nothing_for_other_jobs(
        self, db_session: Session, artifact: File, state: PrintJobState, deleted: bool
    ) -> None:
        build_print_job(
            db_session,
            artifact,
            printer=build_printer(db_session),
            state=state,
            deleted_at=utcnow() if deleted else None,
        )

        restored_jobs.hold_all(db_session)

        assert not _reserved(db_session)

    def test_reserves_a_shared_printer_for_its_newest_print(
        self, db_session: Session, artifact: File
    ) -> None:
        printer = build_printer(db_session)
        _, newest = (
            build_print_job(
                db_session, artifact, printer=printer, state=PrintJobState.PRINTING
            )
            for _ in range(2)
        )

        restored_jobs.hold_all(db_session)

        lease = db_session.get_one(PrinterDispatchLease, printer.id)
        assert lease.job_id == newest.id

    def test_keeps_the_reservation_an_unfinished_print_already_had(
        self, db_session: Session, artifact: File
    ) -> None:
        printer = build_printer(db_session)
        uploading = build_print_job(
            db_session, artifact, printer=printer, state=PrintJobState.UPLOADING
        )
        build_print_job(
            db_session, artifact, printer=printer, state=PrintJobState.PRINTING
        )

        restored_jobs.hold_all(db_session)

        lease = db_session.get_one(PrinterDispatchLease, printer.id)
        assert lease.job_id == uploading.id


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
