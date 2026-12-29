"""A person says how a print came out, and what follows from it.

The verdict may change what Statistics counts and what a revision is worth, but
never what the printer reported, and never a status someone chose by hand.
"""

from datetime import datetime

import pytest
from sqlmodel import Session, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    AutomaticPromotion,
    FailureCategory,
    File,
    FileRevisionStatus,
    PrinterRole,
    PrintJob,
    PrintJobState,
    PrintReview,
    PrintVerdict,
    User,
)
from app.modules.administration import runtime_config
from app.modules.analytics.print_facts import print_outcome
from app.modules.library import commands
from app.modules.printing import fleet, multipart_builds, print_results, print_reviews
from app.modules.printing.print_reviews import Run
from app.schemas.models import FileRevisionUpdate
from app.schemas.multipart_builds import BuildConfirm

GOOD, BAD = PrintVerdict.GOOD, PrintVerdict.BAD
STARTED = datetime(2026, 8, 10, 9)


@pytest.fixture
def owner(make_user) -> User:
    return make_user("owner", superuser=True)


@pytest.fixture
def file(make_file, make_model) -> File:
    return make_file(make_model())


@pytest.fixture
def printer(make_printer):
    return make_printer("Voron")


@pytest.fixture
def completed(make_print_job, file, printer):
    """A completed print, which PrintStash promoted its revision for."""

    def _completed(session: Session) -> PrintJob:
        job = make_print_job(file, printer=printer, state=PrintJobState.COMPLETED)
        print_results.mark_known_good_if_eligible(session, file.id)
        return job

    return _completed


@pytest.fixture
def stopped(make_print_job, file, printer) -> PrintJob:
    """A print someone cancelled while the printer was running it."""
    return make_print_job(
        file, printer=printer, state=PrintJobState.CANCELLED, started_at=STARTED
    )


@pytest.fixture
def failed(make_print_job, file, printer) -> PrintJob:
    """A print the printer reported as failed after it started."""
    return make_print_job(
        file, printer=printer, state=PrintJobState.FAILED, started_at=STARTED
    )


def _status(session: Session, file: File) -> FileRevisionStatus | None:
    session.expire_all()
    return session.get_one(File, file.id).revision_status


class TestSetReview:
    def test_keeps_the_reviewer_with_the_reason(
        self, db_session, owner, completed
    ) -> None:
        job = completed(db_session)

        print_reviews.set_review(
            db_session, owner, job.id, BAD, FailureCategory.ADHESION
        )

        review = db_session.get_one(PrintReview, job.id)
        assert (review.verdict, review.failure_category) == (
            BAD,
            FailureCategory.ADHESION,
        )
        assert review.reviewed_by == owner.id
        db_session.refresh(job)
        assert job.state is PrintJobState.COMPLETED

    def test_a_new_verdict_replaces_the_old_one(
        self, db_session, owner, completed
    ) -> None:
        job = completed(db_session)
        print_reviews.set_review(db_session, owner, job.id, BAD, FailureCategory.CLOG)

        print_reviews.set_review(db_session, owner, job.id, GOOD, None)

        [review] = db_session.exec(select(PrintReview)).all()
        assert (review.verdict, review.failure_category) == (GOOD, None)

    def test_a_print_still_running_has_no_verdict(
        self, db_session, owner, make_print_job, file
    ) -> None:
        job = make_print_job(file, state=PrintJobState.PRINTING, started_at=STARTED)

        with pytest.raises(OperationError) as refused:
            print_reviews.set_review(db_session, owner, job.id, GOOD, None)

        assert refused.value.code == "review_requires_ended_print"

    @pytest.mark.parametrize("state", [PrintJobState.CANCELLED, PrintJobState.FAILED])
    def test_a_print_that_never_started_has_no_verdict(
        self, db_session, owner, make_print_job, file, state
    ) -> None:
        job = make_print_job(file, state=state, started_at=None)

        with pytest.raises(OperationError) as refused:
            print_reviews.set_review(db_session, owner, job.id, BAD, None)

        assert refused.value.code == "review_requires_ended_print"

    @pytest.mark.parametrize(
        ("verdict", "outcome"),
        [(BAD, PrintJobState.FAILED), (GOOD, PrintJobState.COMPLETED)],
    )
    def test_a_stopped_print_counts_as_its_verdict(
        self, db_session, owner, stopped, verdict, outcome
    ) -> None:
        print_reviews.set_review(db_session, owner, stopped.id, verdict, None)

        counted = db_session.exec(
            select(print_outcome()).where(PrintJob.id == stopped.id)
        ).one()
        assert counted is outcome

    @pytest.mark.parametrize(
        ("verdict", "outcome"),
        [(BAD, PrintJobState.FAILED), (GOOD, PrintJobState.COMPLETED)],
    )
    def test_a_failed_print_counts_as_its_verdict(
        self, db_session, owner, failed, verdict, outcome
    ) -> None:
        print_reviews.set_review(db_session, owner, failed.id, verdict, None)

        counted, reported = db_session.exec(
            select(print_outcome(), PrintJob.state).where(PrintJob.id == failed.id)
        ).one()
        assert (counted, reported) == (outcome, PrintJobState.FAILED)

    def test_a_verdict_keeps_the_cancellation_the_printer_reported(
        self, db_session, owner, stopped
    ) -> None:
        print_reviews.set_review(db_session, owner, stopped.id, BAD, None)

        db_session.refresh(stopped)
        assert stopped.state is PrintJobState.CANCELLED

    def test_a_stranger_learns_nothing(self, db_session, completed, make_user) -> None:
        job = completed(db_session)

        with pytest.raises(OperationError) as refused:
            print_reviews.set_review(
                db_session, make_user("stranger"), job.id, BAD, None
            )

        assert refused.value.kind is ErrorKind.NOT_FOUND

    def test_a_viewer_of_the_printer_may_not_say_it(
        self, db_session, completed, printer, make_user, grant_printer_role
    ) -> None:
        job = completed(db_session)
        viewer = make_user("viewer")
        grant_printer_role(viewer, printer, PrinterRole.VIEW)

        with pytest.raises(OperationError) as refused:
            print_reviews.set_review(db_session, viewer, job.id, BAD, None)

        assert refused.value.kind is ErrorKind.FORBIDDEN
        assert db_session.exec(select(PrintReview)).all() == []

    def test_an_operator_of_the_printer_may_say_it(
        self, db_session, completed, printer, make_user, grant_printer_role
    ) -> None:
        job = completed(db_session)
        operator = make_user("operator")
        grant_printer_role(operator, printer, PrinterRole.PRINT)

        review = print_reviews.set_review(db_session, operator, job.id, GOOD, None)

        assert review.verdict is GOOD


class TestKnownGood:
    def test_a_bad_print_withdraws_what_it_alone_proved(
        self, db_session, owner, completed, file
    ) -> None:
        job = completed(db_session)
        assert _status(db_session, file) is FileRevisionStatus.KNOWN_GOOD

        print_reviews.set_review(db_session, owner, job.id, BAD, None)

        assert _status(db_session, file) is None

    def test_the_revision_returns_to_what_it_was(
        self, db_session, owner, make_print_job, make_file, make_model
    ) -> None:
        file = make_file(make_model(), status=FileRevisionStatus.NEEDS_TEST)
        job = make_print_job(file, state=PrintJobState.COMPLETED)
        print_results.mark_known_good_if_eligible(db_session, file.id)

        print_reviews.set_review(db_session, owner, job.id, BAD, None)

        assert _status(db_session, file) is FileRevisionStatus.NEEDS_TEST

    def test_another_good_print_still_proves_it(
        self, db_session, owner, completed, file
    ) -> None:
        completed(db_session)
        job = completed(db_session)

        print_reviews.set_review(db_session, owner, job.id, BAD, None)

        assert _status(db_session, file) is FileRevisionStatus.KNOWN_GOOD

    def test_the_last_print_marked_bad_withdraws_it(
        self, db_session, owner, completed, file
    ) -> None:
        first, second = completed(db_session), completed(db_session)
        print_reviews.set_review(db_session, owner, first.id, BAD, None)

        print_reviews.set_review(db_session, owner, second.id, BAD, None)

        assert _status(db_session, file) is None

    def test_a_failed_print_that_came_out_well_proves_it(
        self, db_session, owner, failed, file
    ) -> None:
        print_reviews.set_review(db_session, owner, failed.id, GOOD, None)

        assert _status(db_session, file) is FileRevisionStatus.KNOWN_GOOD

    def test_a_status_someone_chose_stays(
        self, db_session, owner, completed, file
    ) -> None:
        job = completed(db_session)
        commands.update_file_revision(
            file.model_id,
            file.id,
            FileRevisionUpdate(revision_status=FileRevisionStatus.KNOWN_GOOD),
            owner,
            db_session,
        )

        print_reviews.set_review(db_session, owner, job.id, BAD, None)

        assert _status(db_session, file) is FileRevisionStatus.KNOWN_GOOD
        assert db_session.exec(select(AutomaticPromotion)).all() == []

    @pytest.mark.parametrize(
        "status", [FileRevisionStatus.FAILED, FileRevisionStatus.ARCHIVED]
    )
    @pytest.mark.parametrize("verdict", [GOOD, BAD])
    def test_never_touches_a_failed_or_archived_revision(
        self, db_session, owner, make_print_job, make_file, make_model, status, verdict
    ) -> None:
        file = make_file(make_model(), status=status)
        job = make_print_job(file, state=PrintJobState.COMPLETED)

        print_reviews.set_review(db_session, owner, job.id, verdict, None)

        assert _status(db_session, file) is status

    @pytest.mark.parametrize(
        ("enabled", "status"),
        [(True, FileRevisionStatus.KNOWN_GOOD), (False, None)],
        ids=["on", "off"],
    )
    def test_a_good_print_promotes_only_when_allowed(
        self, db_session, owner, make_print_job, file, enabled, status
    ) -> None:
        runtime_config.set_auto_mark_known_good(db_session, enabled)
        job = make_print_job(file, state=PrintJobState.COMPLETED)

        print_reviews.set_review(db_session, owner, job.id, GOOD, None)

        assert _status(db_session, file) is status


class TestClearReview:
    def test_removing_a_bad_verdict_restores_the_revision(
        self, db_session, owner, completed, file
    ) -> None:
        job = completed(db_session)
        print_reviews.set_review(db_session, owner, job.id, BAD, None)

        print_reviews.clear_review(db_session, owner, job.id)

        assert db_session.exec(select(PrintReview)).all() == []
        assert _status(db_session, file) is FileRevisionStatus.KNOWN_GOOD

    def test_a_print_without_a_verdict_is_left_alone(
        self, db_session, owner, make_print_job, file
    ) -> None:
        job = make_print_job(file, state=PrintJobState.COMPLETED)

        print_reviews.clear_review(db_session, owner, job.id)

        assert _status(db_session, file) is None

    @pytest.mark.parametrize("verdict", [GOOD, BAD])
    @pytest.mark.parametrize("state", [PrintJobState.CANCELLED, PrintJobState.FAILED])
    def test_a_print_that_did_not_finish_proves_nothing_once_unanswered(
        self, db_session, owner, make_print_job, file, verdict, state
    ) -> None:
        job = make_print_job(file, state=state, started_at=STARTED)
        print_reviews.set_review(db_session, owner, job.id, verdict, None)

        print_reviews.clear_review(db_session, owner, job.id)

        assert _status(db_session, file) is None


class TestRetry:
    def test_queueing_a_failed_print_again_drops_its_verdict(
        self, db_session, owner, failed, file
    ) -> None:
        failed.retryable = True
        db_session.commit()
        print_reviews.set_review(db_session, owner, failed.id, GOOD, None)

        fleet.retry_queue_job(db_session, failed.id, owner)

        assert db_session.exec(select(PrintReview)).all() == []
        assert _status(db_session, file) is None


class TestBuildPrints:
    @pytest.fixture
    def attempt(
        self,
        db_session,
        completed,
        file,
        make_multipart_model,
        make_multipart_build,
        make_multipart_build_part,
        make_multipart_build_attempt,
    ):
        """A completed print that made four pieces of a build."""
        build = make_multipart_build(make_multipart_model())
        part = make_multipart_build_part(build, file.model, quantity=4)
        job = completed(db_session)
        return build, make_multipart_build_attempt(part, job, planned_units=4)

    @pytest.mark.parametrize(
        ("valid_units", "verdict"), [(4, GOOD), (1, GOOD), (0, BAD)]
    )
    def test_confirming_the_pieces_is_the_verdict(
        self, db_session, owner, attempt, valid_units, verdict
    ) -> None:
        build, made = attempt

        multipart_builds.confirm(
            db_session,
            owner,
            build,
            made.id,
            BuildConfirm(version=0, idempotency_key="k", valid_units=valid_units),
        )

        assert db_session.get_one(PrintReview, made.job_id).verdict is verdict

    def test_is_not_asked_about_again(self, db_session, owner, attempt) -> None:
        _, made = attempt

        asked = print_reviews.for_jobs(
            db_session, {made.job_id: Run(PrintJobState.COMPLETED, None)}
        )

        assert asked[made.job_id] == {"review": None, "can_review": False}
        with pytest.raises(OperationError) as refused:
            print_reviews.set_review(db_session, owner, made.job_id, GOOD, None)
        assert refused.value.code == "review_belongs_to_build"


class TestForJobs:
    def test_asks_only_about_prints_that_ran_to_an_end(
        self, db_session, make_print_job, make_print_review, file
    ) -> None:
        printing = make_print_job(file, state=PrintJobState.PRINTING)
        waiting = make_print_job(file, state=PrintJobState.COMPLETED)
        judged = make_print_job(file, state=PrintJobState.COMPLETED)
        stopped = make_print_job(
            file, state=PrintJobState.CANCELLED, started_at=STARTED
        )
        broken = make_print_job(file, state=PrintJobState.FAILED, started_at=STARTED)
        never_ran = make_print_job(file, state=PrintJobState.CANCELLED, started_at=None)
        never_sent = make_print_job(file, state=PrintJobState.FAILED, started_at=None)
        make_print_review(judged, verdict=GOOD)
        jobs = (printing, waiting, judged, stopped, broken, never_ran, never_sent)

        rows = print_reviews.for_jobs(db_session, {job.id: Run.of(job) for job in jobs})

        assert [rows[job.id]["can_review"] for job in jobs] == [
            False,
            True,
            True,
            True,
            True,
            False,
            False,
        ]
        assert rows[waiting.id]["review"] is None
        assert rows[judged.id]["review"].verdict is GOOD

    def test_a_reader_sees_the_verdict_without_the_question(
        self, db_session, make_print_job, make_print_review, file
    ) -> None:
        job = make_print_job(file, state=PrintJobState.COMPLETED)
        make_print_review(job)

        rows = print_reviews.for_jobs(
            db_session, {job.id: Run.of(job)}, may_review=False
        )

        assert rows[job.id]["review"].verdict is BAD
        assert rows[job.id]["can_review"] is False
