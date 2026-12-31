"""Report windows and source selection against real financial persistence."""

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import event
from sqlmodel import Session

from app.db.models import User
from app.modules.printing.expenses.reporting.read import read
from app.schemas.cost_reports import CostReportQuery
from tests.factories.cost_reports import CUT, END, START, MakeAttempt, SaveReceipt
from tests.factories.cost_reports import admin as admin
from tests.factories.cost_reports import make_attempt as make_attempt
from tests.factories.cost_reports import save_receipt as save_receipt


class TestRead:
    def test_selects_receipt_at_cut(
        self,
        db_session: Session,
        admin: User,
        make_attempt: MakeAttempt,
        save_receipt: SaveReceipt,
    ) -> None:
        attempt = make_attempt()
        original = save_receipt(attempt, material="2")
        save_receipt(
            attempt, currency="USD", material="8", at=START + timedelta(days=1)
        )
        params = CostReportQuery(currency="EUR", start=START, end=END, as_of=START)
        first = read(db_session, admin, params).report
        later = read(db_session, admin, params.model_copy(update={"as_of": CUT})).report
        assert [item.receipt_id for item in first.attempts] == [original.receipt_id]
        assert first.totals.attempts.known_cost == Decimal("2")
        assert later.attempts == []
        assert later.totals.attempts.known_cost is None

    def test_effective_day_uses_local_zone(
        self,
        db_session: Session,
        admin: User,
        make_attempt: MakeAttempt,
        save_receipt: SaveReceipt,
    ) -> None:
        make_attempt(START - timedelta(microseconds=1))
        before_midnight = make_attempt(START + timedelta(hours=21), length=3600)
        local_midnight = make_attempt(START + timedelta(hours=22), length=7200)
        make_attempt(END)
        save_receipt(before_midnight, mwh=0, observed=1800)
        save_receipt(local_midnight, mwh=2_000_000, observed=5400)
        result = read(
            db_session,
            admin,
            CostReportQuery(
                currency="EUR",
                start=START,
                end=END,
                as_of=CUT,
                timezone="Europe/Madrid",
            ),
        ).report
        assert [item.attempt_id for item in result.attempts] == [
            before_midnight,
            local_midnight,
        ]
        assert [day.day.isoformat() for day in result.days] == [
            "2026-03-29",
            "2026-03-30",
        ]
        coverage = result.totals.attempts.counter_coverage
        assert coverage.observed_seconds == Decimal(7200)
        assert coverage.possible_seconds == Decimal(10800)
        assert coverage.attempts.model_dump() == {"n": 2, "eligible": 2}

    def test_coverage_counts_only_prints_a_meter_actually_saw(
        self,
        db_session: Session,
        admin: User,
        make_attempt: MakeAttempt,
        save_receipt: SaveReceipt,
    ) -> None:
        # A meter that recorded zero seconds saw nothing: the print has no reading.
        seen = make_attempt(START + timedelta(hours=1), length=3600)
        unseen = make_attempt(START + timedelta(hours=3), length=3600)
        save_receipt(seen, mwh=1_000_000, observed=1800)
        save_receipt(unseen, mwh=0, observed=0)
        result = read(
            db_session,
            admin,
            CostReportQuery(currency="EUR", start=START, end=END, as_of=CUT),
        ).report
        coverage = result.totals.attempts.counter_coverage
        assert coverage.observed_seconds == Decimal(1800)
        assert coverage.attempts.model_dump() == {"n": 1, "eligible": 2}

    def test_statement_count_is_independent_of_attempts(
        self,
        db_session: Session,
        admin: User,
        make_attempt: MakeAttempt,
    ) -> None:
        selected = CostReportQuery(currency="EUR", start=START, end=END, as_of=CUT)
        actor_id = admin.id
        bind = db_session.get_bind()
        captured: list[str] = []

        def statement(_conn, _cursor, sql, _parameters, _context, _executemany):
            if sql.lstrip().startswith("SELECT"):
                captured.append(sql)

        def selects() -> int:
            # Keep test setup and actor loading outside the measurement.
            actor = db_session.get(User, actor_id)
            assert actor is not None
            captured.clear()
            read(db_session, actor, selected, export=True)
            return len(captured)

        event.listen(bind, "before_cursor_execute", statement)
        try:
            empty = selects()
            for _ in range(24):
                make_attempt()
            populated = selects()
        finally:
            event.remove(bind, "before_cursor_execute", statement)
        assert empty == populated == 7

    def test_unknown_electricity_preserves_known_components(
        self,
        db_session: Session,
        admin: User,
        make_attempt: MakeAttempt,
        save_receipt: SaveReceipt,
    ) -> None:
        attempt = make_attempt()
        save_receipt(attempt, material="2", electricity=None, mwh=1_000_000)
        selected = CostReportQuery(currency="EUR", start=START, end=END, as_of=CUT)
        view = read(db_session, admin, selected).report
        row = view.attempts[0]
        assert row.known_cost == Decimal(2)
        assert row.complete_cost is None
        assert row.missing == ("electricity",)
        assert row.energy_kwh == Decimal(1)
        assert view.totals.ledger["attempt"].unknown_entries == 1
