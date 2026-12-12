"""Settlement deadlines and receipts remain durable across Job delivery."""

from datetime import timedelta

import pytest
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import PrintJobState
from app.db.models.attempt_receipts import AttemptReceipt, AttemptSettlement
from app.db.models.production_attempts import ProductionAttempt, ProductionAttemptSource
from app.modules.printing.expenses import jobs


@pytest.fixture
def attempt(db_session: Session) -> ProductionAttempt:
    row = ProductionAttempt(
        historical_job_id=1,
        ordinal=1,
        file_id=1,
        model_id=1,
        remote_filename="plate.gcode",
        source=ProductionAttemptSource.MANUAL,
        state=PrintJobState.FAILED,
        progress=0.25,
        finished_at=utcnow(),
    )
    db_session.add(row)
    db_session.flush()
    return row


class TestJobs:
    def test_awaits_terminal_state(
        self, db_session: Session, attempt: ProductionAttempt
    ) -> None:
        attempt.state = PrintJobState.PRINTING
        attempt.finished_at = None
        jobs.request(db_session, attempt)
        assert db_session.get(AttemptSettlement, attempt.id) is None

    def test_recovers_deadline(
        self, db_session: Session, attempt: ProductionAttempt
    ) -> None:
        jobs.request(db_session, attempt)
        db_session.commit()
        db_session.expire_all()
        source = jobs.SettlementSource()
        now = utcnow()
        assert source.pending(db_session, now=now, limit=1) == []
        assert source.next_due(db_session, now=now) is not None
        work = source.pending(db_session, now=now + timedelta(minutes=11), limit=1)
        assert [item.subject_key for item in work] == [f"attempt/{attempt.id}"]

    def test_withdraws_cancelled_deadline(
        self, db_session: Session, attempt: ProductionAttempt
    ) -> None:
        jobs.request(db_session, attempt)
        db_session.flush()
        jobs.cancel(db_session, f"attempt/{attempt.id}")
        assert (
            jobs.SettlementSource().pending(
                db_session, now=utcnow() + timedelta(days=1), limit=1
            )
            == []
        )

    def test_redelivery_is_idempotent(
        self, db_session: Session, attempt: ProductionAttempt
    ) -> None:
        jobs.request(db_session, attempt)
        db_session.flush()
        assert attempt.id is not None
        row = db_session.get(AttemptSettlement, attempt.id)
        assert row is not None
        row.due_at = utcnow() - timedelta(minutes=1)
        db_session.commit()
        for _ in range(2):
            jobs.settle(db_session, attempt.id)
            db_session.commit()
        assert len(db_session.exec(select(AttemptReceipt)).all()) == 1
