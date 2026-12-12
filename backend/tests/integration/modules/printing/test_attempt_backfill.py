"""Upgrading preserves legacy amounts without certifying a meter retroactively."""

from datetime import timedelta

from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import PrintJobState
from app.db.models.production_attempts import ProductionAttempt
from app.modules.printing import attempt_backfill
from tests.factories.library import build_file, build_model
from tests.factories.printers import build_print_job, build_printer


class TestAttemptBackfill:
    def test_resumes_historical_cursor(self, db_session: Session) -> None:
        printer = build_printer(db_session)
        file = build_file(db_session, build_model(db_session))
        for value in (0.0, 0.123456789):
            build_print_job(
                db_session,
                file,
                printer=printer,
                state=PrintJobState.COMPLETED,
                started_at=utcnow() - timedelta(minutes=30),
                finished_at=utcnow(),
                energy_kwh=value,
                cost=2.15,
            )
        db_session.commit()
        assert attempt_backfill.advance(db_session, limit=1) == 1
        db_session.commit()
        assert attempt_backfill.advance(db_session, limit=1) == 1
        db_session.commit()
        assert attempt_backfill.advance(db_session, limit=1) == 0
        rows = db_session.exec(select(ProductionAttempt)).all()
        assert sorted(row.energy_kwh for row in rows if row.energy_kwh is not None) == [
            0,
            0.123456789,
        ]
        assert all(row.energy_source is None and row.cost == 2.15 for row in rows)

    def test_skips_legacy_transport_failure(self, db_session: Session) -> None:
        file = build_file(db_session, build_model(db_session))
        build_print_job(
            db_session,
            file,
            printer=build_printer(db_session),
            state=PrintJobState.FAILED,
            finished_at=utcnow(),
            error="upload_failed",
        )
        db_session.commit()
        assert attempt_backfill.advance(db_session) == 0
        assert db_session.exec(select(ProductionAttempt)).first() is None
