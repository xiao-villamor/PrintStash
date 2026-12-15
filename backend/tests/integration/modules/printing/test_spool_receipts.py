"""A retried dispatch retires its live receipt reference without losing evidence.

An observing receipt holds no finalized claim and is dropped. A finalized one
keeps its row for accounting and replay but no longer follows the job.
"""

from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import SpoolConsumptionReceipt
from app.db.models.spool_consumption import SpoolConsumptionState
from app.modules.printing import spool_receipts
from tests.factories.library import build_file, build_model
from tests.factories.ops import build_spool_consumption_receipt
from tests.factories.printers import build_print_job, build_printer


def _job_receipt(db_session: Session, state: SpoolConsumptionState):
    printer = build_printer(db_session)
    job = build_print_job(db_session, build_file(db_session, build_model(db_session)))
    assert job.id is not None and printer.id is not None
    receipt = build_spool_consumption_receipt(
        db_session,
        printer.id,
        finished_at=None if state is SpoolConsumptionState.OBSERVING else utcnow(),
        state=state,
        print_job_ref=job.id,
        print_job_id=job.id,
    )
    db_session.commit()
    return job, receipt


class TestSpoolReceipts:
    def test_job_without_a_spool_target_has_no_finalized_receipt(
        self, db_session: Session
    ) -> None:
        job, _ = _job_receipt(db_session, SpoolConsumptionState.APPLIED)

        assert spool_receipts.current_finalized_id(db_session, job) is None

    def test_retry_without_a_receipt_changes_nothing(self, db_session: Session) -> None:
        spool_receipts.retire_for_retry(db_session, 999_999)

        assert spool_receipts.for_job(db_session, 999_999) is None

    def test_retry_drops_an_observing_receipt(self, db_session: Session) -> None:
        job, receipt = _job_receipt(db_session, SpoolConsumptionState.OBSERVING)
        assert job.id is not None

        spool_receipts.retire_for_retry(db_session, job.id)
        db_session.flush()

        assert db_session.get(SpoolConsumptionReceipt, receipt.id) is None

    def test_retry_keeps_a_finalized_receipt(self, db_session: Session) -> None:
        job, receipt = _job_receipt(db_session, SpoolConsumptionState.APPLIED)
        assert job.id is not None

        spool_receipts.retire_for_retry(db_session, job.id)
        db_session.flush()

        kept = db_session.get(SpoolConsumptionReceipt, receipt.id)
        assert kept is not None
        assert kept.print_job_ref is None
