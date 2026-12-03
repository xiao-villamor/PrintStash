"""Transactional print-job capture covers direct SQL as well as ORM writes."""

import pytest
from sqlalchemy import delete, text, update

from app.db.models import PrintJob, PrintJobState

_LOOKUP = text(
    "SELECT revision, applied_revision FROM analytics_changes WHERE fact_kind = 'print_job' AND subject_id = :id"
)


class TestPrintJobCapture:
    def test_records_the_insert(
        self, db_session, make_file, make_model, make_print_job
    ):
        job = make_print_job(make_file(make_model()))

        assert db_session.execute(_LOOKUP, {"id": job.id}).one() == (1, 0)

    @pytest.mark.parametrize("operation", ["update", "delete"])
    def test_records_core_mutations(
        self, db_session, make_file, make_model, make_print_job, operation
    ):
        job = make_print_job(make_file(make_model()))
        params = {"id": job.id}
        statements = {
            "update": update(PrintJob)
            .where(PrintJob.id == job.id)
            .values(state=PrintJobState.COMPLETED),
            "delete": delete(PrintJob).where(PrintJob.id == job.id),
        }

        db_session.execute(statements[operation])
        db_session.commit()

        assert db_session.execute(_LOOKUP, params).one() == (2, 0)

    def test_rolls_back_the_revision(
        self, db_session, make_file, make_model, make_print_job
    ):
        job = make_print_job(make_file(make_model()))
        params = {"id": job.id}

        db_session.execute(update(PrintJob).where(PrintJob.id == job.id).values(cost=5))
        db_session.rollback()

        assert db_session.execute(_LOOKUP, params).one() == (1, 0)

    def test_ignores_a_noop(self, db_session, make_file, make_model, make_print_job):
        job = make_print_job(make_file(make_model()))

        db_session.execute(
            update(PrintJob).where(PrintJob.id == job.id).values(state=job.state)
        )
        db_session.commit()

        assert db_session.execute(_LOOKUP, {"id": job.id}).one() == (1, 0)
