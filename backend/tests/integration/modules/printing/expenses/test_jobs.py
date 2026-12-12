"""Settlement deadlines and receipts remain durable across Job delivery."""

from datetime import timedelta

import pytest
from sqlmodel import Session, select

from app.core.time import ensure_utc, utcnow
from app.db.models import PrintJobState
from app.db.models.attempt_receipts import AttemptReceipt, AttemptSettlement
from app.db.models.energy import EnergyBinding
from app.db.models.production_attempts import ProductionAttempt, ProductionAttemptSource
from app.modules.printing.expenses import jobs
from tests._statements import StatementLog
from tests.factories.energy_meters import MINUTE, START, Meter
from tests.factories.energy_meters import meter as meter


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

    @pytest.mark.parametrize(
        ("size", "publication", "delay"),
        [(3, 30, 120), (30, 115, 230), (30, 3600, 600)],
    )
    def test_material_page_uses_meter_deadlines(
        self,
        db_session: Session,
        meter: Meter,
        sql_statements: StatementLog,
        size: int,
        publication: int,
        delay: int,
    ) -> None:
        binding = db_session.get(EnergyBinding, meter.bind())
        assert binding is not None
        binding.publication_s = publication
        rows = [
            meter.attempt((START, START + MINUTE), ordinal=i + 1) for i in range(size)
        ]
        active = meter.attempt(
            (START, None), ordinal=size + 1, state=PrintJobState.PRINTING
        )
        existing = utcnow() + timedelta(days=1)
        assert rows[0].id is not None
        db_session.add(AttemptSettlement(attempt_id=rows[0].id, due_at=existing))
        db_session.flush()
        before = utcnow()
        with sql_statements.recording():
            jobs.request(db_session, [*rows, active])
            db_session.flush()
        after = utcnow()
        reads = [
            item for item in sql_statements.statements if item.sql.startswith("SELECT")
        ]
        assert len(reads) == 2
        work = {
            row.attempt_id: row.due_at
            for row in db_session.exec(select(AttemptSettlement))
        }
        assert active.id not in work
        first = work[rows[0].id]
        assert first is not None and ensure_utc(first) == existing
        for row in rows[1:]:
            assert row.id is not None
            due = work[row.id]
            assert due is not None
            requested = ensure_utc(due) - timedelta(seconds=delay)
            assert ensure_utc(before) <= requested <= ensure_utc(after)
