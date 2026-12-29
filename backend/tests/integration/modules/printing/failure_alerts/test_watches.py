"""Finding what to photograph costs the same however much history a vault has.

This question is asked whenever a print changes and every time a photo is due,
also on a Raspberry Pi with years of prints. When this goes red it walks the
whole print history, or a print that starts is not noticed until much later.
"""

from datetime import timedelta

import pytest
from sqlmodel import col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    FailureDetector,
    File,
    Job,
    JobKind,
    Model,
    PrinterFailureSettings,
    PrintJob,
    PrintJobState,
)
from app.db.models.failure_alerts import FailureAlertState, WatchProblem
from app.modules.printing import production_attempts
from app.modules.printing.failure_alerts import alerts, watches
from app.modules.printing.failure_alerts.watches import WatchSource, backoff
from tests.factories.library_scale import build_library_at_scale
from tests.factories.print_history_scale import build_print_history_at_scale
from tests.fakes.sqlite_work import query_plans, sqlite_work


@pytest.fixture
def watched(make_failure_detector, watched_printer, start_print, make_failure_watch):
    make_failure_detector()
    job = start_print(watched_printer)
    return make_failure_watch(job, due=False)


class TestBackoff:
    def test_waits_longer_after_each_failure(self) -> None:
        waits = [backoff(failures).total_seconds() for failures in range(1, 5)]

        assert waits == [30, 60, 120, 240]

    def test_never_waits_more_than_five_minutes(self) -> None:
        assert backoff(10_000) == timedelta(minutes=5)


class TestNextDue:
    def test_is_the_next_photo(self, db_session, watched) -> None:
        due = WatchSource().next_due(db_session, now=utcnow())

        assert due == ensure_utc(watched.due_at)

    def test_is_never_without_a_watched_print(self, db_session) -> None:
        assert WatchSource().next_due(db_session, now=utcnow()) is None


class TestPending:
    def test_nothing_before_the_next_photo(self, db_session, watched) -> None:
        assert WatchSource().pending(db_session, now=utcnow(), limit=10) == []

    @pytest.mark.parametrize("analyzed", [False, True])
    def test_cost_does_not_grow_with_the_print_history(
        self, db_session, watched, watched_printer, no_planner_statistics, analyzed
    ) -> None:
        if analyzed:
            db_session.connection().exec_driver_sql("ANALYZE print_jobs")
            db_session.commit()
        build_library_at_scale(db_session, collections=10, models=2022)
        unprinted = select(Model.id).where(col(Model.id).not_in(select(File.model_id)))
        model_ids = db_session.exec(unprinted).all()
        now = utcnow()

        def look(models, prints: int) -> tuple[int, list[str]]:
            build_print_history_at_scale(
                db_session,
                model_ids=models,
                printer_ids=[watched_printer.id],
                prints=prints,
                start=now - timedelta(days=30),
                spacing=timedelta(minutes=1),
            )
            db_session.expire_all()
            with query_plans(db_session) as plans, sqlite_work(db_session) as work:
                WatchSource().pending(db_session, now=now, limit=10)
                WatchSource().next_due(db_session, now=now)
                alerts.open_alerts(db_session)
            return work.instructions, plans

        small, _ = look(model_ids[:20], 20)
        large, plans = look(model_ids[20:2020], 2000)

        assert large - small <= 2000, "\n".join(plans)


class TestPrintChanged:
    def test_a_print_that_starts_is_looked_at_at_once(
        self,
        make_failure_detector,
        watched_printer,
        start_print,
        workshop,
        work_engine,
        db_session,
    ) -> None:
        make_failure_detector()
        job = start_print(watched_printer, PrintJobState.STARTED)

        job.state = PrintJobState.PRINTING
        production_attempts.record(db_session, job)
        db_session.commit()
        work_engine.drain()

        assert workshop.photographed == [watched_printer.id]

    def test_a_printer_without_the_switch_starts_no_work(
        self,
        make_failure_detector,
        make_printer,
        start_print,
        workshop,
        work_engine,
        db_session,
    ) -> None:
        make_failure_detector()
        job = start_print(make_printer(), PrintJobState.STARTED)

        job.state = PrintJobState.PRINTING
        production_attempts.record(db_session, job)
        db_session.commit()
        work_engine.drain()

        started = select(Job).where(Job.kind == JobKind.PRINTING_FAILURE_WATCH)
        assert db_session.exec(started).all() == []


class TestRaiseAlert:
    def test_a_print_that_ended_meanwhile_raises_nothing(
        self, db_session, watched, alerts_of, start_print
    ) -> None:
        job = db_session.get(PrintJob, watched.job_id)
        job.state = PrintJobState.COMPLETED
        db_session.commit()

        raised = watches.raise_alert(
            db_session, watched.job_id, photo_id=None, now=utcnow()
        )

        assert raised is None

    def test_an_open_alert_is_not_repeated(
        self, db_session, watched, make_failure_alert, alerts_of
    ) -> None:
        job = db_session.get(PrintJob, watched.job_id)
        make_failure_alert(job)

        watches.raise_alert(db_session, job.id, photo_id=None, now=utcnow())
        db_session.commit()

        assert len(alerts_of(job)) == 1


class TestPlanPass:
    @pytest.mark.parametrize("cause", ["switch-off", "detector-gone", "printer-gone"])
    def test_a_print_that_is_no_longer_watched_ends_its_alert(
        self,
        cause,
        db_session,
        watched,
        watched_printer,
        make_failure_alert,
        alerts_of,
    ) -> None:
        job = db_session.get(PrintJob, watched.job_id)
        make_failure_alert(job)
        stop = {
            "switch-off": lambda: db_session.delete(
                db_session.get(PrinterFailureSettings, watched_printer.id)
            ),
            "detector-gone": lambda: db_session.delete(
                db_session.get(FailureDetector, 1)
            ),
            "printer-gone": lambda: setattr(watched_printer, "deleted_at", utcnow()),
        }
        stop[cause]()
        db_session.commit()

        watches.plan_pass(db_session, now=utcnow())
        db_session.commit()

        assert [alert.state for alert in alerts_of(job)] == [FailureAlertState.ENDED]

    def test_a_watch_with_a_problem_is_still_reserved_when_due(
        self,
        db_session,
        make_failure_detector,
        watched_printer,
        start_print,
        make_failure_watch,
    ) -> None:
        make_failure_detector()
        job = start_print(watched_printer)
        make_failure_watch(job, problem=WatchProblem.NO_CAMERA, failures=3)

        plan = watches.plan_pass(db_session, now=utcnow())

        assert plan is not None
        assert [due.job_id for due in plan.prints] == [job.id]
