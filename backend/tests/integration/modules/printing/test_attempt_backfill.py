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
            start_requested_at=None,
        )
        db_session.commit()
        assert attempt_backfill.advance(db_session) == 0
        assert db_session.exec(select(ProductionAttempt)).first() is None


class _Context:
    def __init__(self, *, cancelled: bool = False) -> None:
        self._cancelled = cancelled
        self.results: list[dict] = []

    def cancelled(self) -> bool:
        return self._cancelled

    def update(self, *, result: dict) -> None:
        self.results.append(result)


def _completed_job(db_session: Session, **overrides) -> None:
    file = build_file(db_session, build_model(db_session))
    build_print_job(
        db_session,
        file,
        printer=build_printer(db_session),
        finished_at=utcnow(),
        **{"state": PrintJobState.COMPLETED, **overrides},
    )
    db_session.commit()


class TestBackfillSource:
    def test_offers_nothing_without_capacity(self, db_session: Session) -> None:
        source = attempt_backfill.BackfillSource()

        assert source.pending(db_session, now=utcnow(), limit=0) == []
        assert source.next_due(db_session, now=utcnow()) is None

    def test_offers_nothing_without_legacy_jobs(self, db_session: Session) -> None:
        source = attempt_backfill.BackfillSource()

        assert source.pending(db_session, now=utcnow(), limit=1) == []

    def test_offers_one_pass_until_the_ceiling(self, db_session: Session) -> None:
        _completed_job(db_session)
        source = attempt_backfill.BackfillSource()

        offered = source.pending(db_session, now=utcnow(), limit=1)
        attempt_backfill.advance(db_session)
        db_session.commit()

        assert [item.subject_key for item in offered] == [attempt_backfill.SUBJECT]
        assert source.pending(db_session, now=utcnow(), limit=1) == []

    def test_pause_holds_the_pass_until_retried(self, db_session: Session) -> None:
        _completed_job(db_session)
        source = attempt_backfill.BackfillSource()

        attempt_backfill._pause(db_session, attempt_backfill.SUBJECT)
        db_session.commit()
        paused = source.pending(db_session, now=utcnow(), limit=1)
        resumed = attempt_backfill._retry(db_session, attempt_backfill.SUBJECT)

        assert paused == []
        assert resumed is True

    def test_skips_a_job_that_never_finished(self, db_session: Session) -> None:
        _completed_job(db_session, state=PrintJobState.QUEUED)

        assert attempt_backfill.advance(db_session) == 0


class TestBackfillStep:
    def test_stops_when_cancelled(self) -> None:
        ctx = _Context(cancelled=True)

        attempt_backfill._step(ctx)  # pyright: ignore[reportArgumentType]

        assert ctx.results == []

    def test_reports_the_cursor_it_reached(self, db_session: Session) -> None:
        _completed_job(db_session)
        ctx = _Context()

        attempt_backfill._step(ctx)  # pyright: ignore[reportArgumentType]

        (result,) = ctx.results
        assert result["linked"] == 1
        assert result["through"] == result["ceiling"]
