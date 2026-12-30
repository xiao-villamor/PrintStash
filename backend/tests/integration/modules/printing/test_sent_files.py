"""A job is a print only when its start was requested or observed.

PrintStash stores a transfer as a job of its own. A file that was only sent ends
as completed and a refused upload as failed, though nothing printed. Every reader
that counts prints has to leave both out, and has to keep a print whose start was
requested and failed. One reader that forgets shows a print nobody made.
"""

from datetime import timedelta

import pytest
from sqlmodel import col, select

from app.core.time import utcnow
from app.db.models import (
    FileRevisionStatus,
    Model,
    PrintJobState,
    PrintVerdict,
    ProductionAttempt,
)
from app.modules.analytics.monthly_prints import monthly_printer_totals
from app.modules.library.model_views import (
    card_revisions,
    design_history,
    listing,
    pagination,
)
from app.modules.library.model_views.pagination import narrowed_sort_value
from app.modules.library.model_views.statistics import (
    print_statistics,
    printer_print_history,
    stats_window,
)
from app.modules.printing import (
    attempt_backfill,
    print_results,
    print_reviews,
    production_attempts,
)
from app.modules.printing.print_reviews import Run
from app.modules.printing.sent_files import prints_among
from app.modules.workshop_home import layout
from app.modules.workshop_home.layout import HomeWidget
from app.schemas.models import ModelFilters, ModelSort
from tests.factories import build_design_version

COMPLETED = PrintJobState.COMPLETED
FAILED = PrintJobState.FAILED
ONLY_SENT = {"start_requested_at": None}


@pytest.fixture
def printer(make_printer):
    return make_printer("X1")


@pytest.fixture
def admin(make_user):
    return make_user(superuser=True)


@pytest.fixture
def file(db_session, make_model, make_file):
    model = make_model()
    version = build_design_version(db_session, model)
    made = make_file(model, design_version=version, recommended=True)
    db_session.refresh(model)
    return made


@pytest.fixture
def end(make_print_job, file, printer):
    """One job of the file that ended an hour ago."""

    def _end(state, **facts):
        facts = {"actual_duration_s": 60, "cost": 1.0, **facts}
        ended = utcnow() - timedelta(hours=1)
        return make_print_job(
            file, printer=printer, state=state, finished_at=ended, **facts
        )

    return _end


@pytest.fixture
def one_failed_start(end):
    """A sent file, a refused upload, and a print whose start failed."""
    end(COMPLETED, **ONLY_SENT)
    end(FAILED, **ONLY_SENT)
    return end(FAILED)


class TestPrintsAmong:
    @pytest.mark.parametrize("state", [COMPLETED, FAILED, PrintJobState.CANCELLED])
    def test_leaves_out_a_job_without_a_start(self, db_session, end, state):
        job = end(state, **ONLY_SENT)

        assert prints_among(db_session, [job.id]) == set()

    @pytest.mark.parametrize(
        "evidence",
        [
            pytest.param({"start_requested_at": utcnow()}, id="requested"),
            pytest.param({"started_at": utcnow()}, id="observed"),
            pytest.param({"provider_started_at": utcnow()}, id="told-by-printer"),
            pytest.param({"progress": 1.0}, id="resolved-as-printed"),
            pytest.param({"source": "external"}, id="seen-at-the-printer"),
            pytest.param({"source": "archive"}, id="imported"),
        ],
    )
    @pytest.mark.parametrize("state", [COMPLETED, FAILED])
    def test_keeps_a_job_with_a_start(self, db_session, end, evidence, state):
        job = end(state, **(ONLY_SENT | evidence))

        assert prints_among(db_session, [job.id]) == {job.id}

    def test_keeps_a_print_whose_retry_failed_to_upload(self, db_session, end):
        job = end(FAILED, started_at=utcnow())
        production_attempts.record(db_session, job, observed=True)
        production_attempts.retire_for_retry(db_session, job)
        job.start_requested_at = None
        db_session.commit()

        assert job.started_at is None
        assert prints_among(db_session, [job.id]) == {job.id}

    def test_keeps_a_print_somebody_judged(self, db_session, end, make_print_review):
        job = end(COMPLETED, **ONLY_SENT)
        make_print_review(job, verdict=PrintVerdict.GOOD)

        assert prints_among(db_session, [job.id]) == {job.id}

    def test_asks_nothing_about_no_jobs(self, db_session):
        assert prints_among(db_session, []) == set()


class TestReadersOfPrints:
    def test_the_dashboard_counts_the_failed_start(self, db_session, one_failed_start):
        read = print_statistics(db_session, stats_window("30d", None, None))

        assert (read.total_prints, read.outcomes.failed) == (0, 1)
        assert [(row.failed, row.completed) for row in read.printer_failures] == [
            (1, 0)
        ]

    def test_the_monthly_report_counts_the_failed_start(
        self, db_session, one_failed_start
    ):
        [month] = monthly_printer_totals(db_session)

        assert (month.completed, month.failed) == (0, 1)

    def test_the_printer_history_counts_the_failed_start(
        self, db_session, printer, one_failed_start
    ):
        read = printer_print_history(
            db_session, printer.id, stats_window("30d", None, None), 10, 0
        )

        assert (read.totals.completed, read.totals.failed) == (0, 1)

    def test_a_card_shows_nothing_for_sent_files(self, db_session, admin, end):
        end(COMPLETED, **ONLY_SENT)
        end(FAILED, **ONLY_SENT)

        [card] = listing.list_items(db_session, admin, limit=10)

        assert card.print_summary is None or (
            card.print_summary.success_rate,
            card.print_summary.last_printed_at,
            card.print_summary.average_duration_s,
            card.print_summary.total_cost,
        ) == (None, None, None, None)

    @pytest.mark.parametrize(
        "sort",
        [ModelSort.SUCCESS_DESC, ModelSort.PRINTED_DESC],
    )
    def test_a_sent_file_sorts_like_no_print(
        self, db_session, admin, make_model, make_file, make_print_job, end, sort
    ):
        end(COMPLETED, **ONLY_SENT)
        printed = make_print_job(
            make_file(make_model("Printed")),
            state=COMPLETED,
            finished_at=utcnow() - timedelta(days=9),
        )

        page = pagination.page_items(
            db_session, admin, filters=ModelFilters(), sort=sort
        )
        narrowed = db_session.exec(
            select(narrowed_sort_value(sort)).where(col(Model.id) != printed.model_id)
        ).all()

        assert page.items[0].id == printed.model_id
        assert set(narrowed) == {None}

    def test_a_design_version_counts_the_failed_start(
        self, db_session, file, one_failed_start
    ):
        [version] = design_history.history(db_session, file.model).items

        assert (version.prints.completed, version.prints.failed) == (0, 1)

    def test_a_card_revision_counts_the_failed_start(
        self, db_session, file, one_failed_start
    ):
        outcomes = card_revisions._print_outcomes(db_session, {file.model_id: file.id})

        assert [(row.state, row.count) for row in outcomes[file.id]] == [(FAILED, 1)]

    @pytest.mark.parametrize(("facts", "shown"), [(ONLY_SENT, False), ({}, True)])
    def test_home_waits_for_a_print(self, db_session, admin, end, facts, shown):
        end(COMPLETED, **facts)

        placed = {row.widget for row in layout.default_layout(db_session, admin)}

        assert (HomeWidget.PRINT_MONTH in placed) is shown

    @pytest.mark.parametrize("state", [COMPLETED, FAILED])
    def test_nobody_is_asked_how_a_sent_file_came_out(self, db_session, end, state):
        job = end(state, **ONLY_SENT)

        rows = print_reviews.for_jobs(db_session, {job.id: Run.of(job)})

        assert rows[job.id]["can_review"] is False

    def test_a_sent_file_does_not_prove_a_revision(self, db_session, admin, file, end):
        end(COMPLETED, **ONLY_SENT)
        printed = end(COMPLETED)
        print_results.mark_known_good_if_eligible(db_session, file.id)

        print_reviews.set_review(db_session, admin, printed.id, PrintVerdict.BAD, None)

        db_session.refresh(file)
        assert file.revision_status is not FileRevisionStatus.KNOWN_GOOD

    def test_an_upgrade_invents_no_attempt_for_a_sent_file(self, db_session, end):
        end(COMPLETED, **ONLY_SENT)
        printed = end(COMPLETED)

        attempt_backfill.advance(db_session)
        db_session.commit()

        attempts = db_session.exec(select(ProductionAttempt.job_id)).all()
        assert attempts == [printed.id]
