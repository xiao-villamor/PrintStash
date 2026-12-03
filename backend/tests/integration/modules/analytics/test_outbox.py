"""An acknowledgement cannot discard a newer committed print-job revision."""

from sqlalchemy import update

from app.db.models import PrintJob
from app.modules.analytics.outbox import (
    PendingPrintJob,
    acknowledge_print_jobs,
    pending_print_jobs,
)


class TestPendingPrintJobs:
    def test_reads_pending_identities(
        self, db_session, make_print_job, make_file, make_model
    ):
        job = make_print_job(make_file(make_model()))

        assert pending_print_jobs(db_session) == [PendingPrintJob(job.id, 1)]


class TestAcknowledge:
    def test_clears_the_acknowledged_revision(
        self, db_session, make_print_job, make_file, make_model
    ):
        make_print_job(make_file(make_model()))
        [change] = pending_print_jobs(db_session)

        assert acknowledge_print_jobs(db_session, [change]) == 1
        db_session.commit()

        assert pending_print_jobs(db_session) == []
        assert acknowledge_print_jobs(db_session, [change]) == 0

    def test_keeps_a_newer_revision_pending(
        self, db_session, make_print_job, make_file, make_model
    ):
        job = make_print_job(make_file(make_model()))
        [stale] = pending_print_jobs(db_session)
        db_session.execute(update(PrintJob).where(PrintJob.id == job.id).values(cost=1))
        db_session.commit()

        assert acknowledge_print_jobs(db_session, [stale]) == 0

        assert pending_print_jobs(db_session) == [PendingPrintJob(job.id, 2)]
