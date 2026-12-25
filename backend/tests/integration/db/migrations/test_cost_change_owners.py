"""Costs stay complete when a populated vault crosses the per-record ledger."""

from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import AnalyticsChange, AnalyticsFactKind, ExpensePeriod
from app.modules.analytics.outbox import record_cost_changes
from tests.containers import fresh_postgres_database
from tests.factories.identity import build_user
from tests.factories.migration_rows import orm_writable
from tests.factories.printers import build_printer

_PREVIOUS = "ca99aa40df4c"
_FULL_PASS = (AnalyticsFactKind.COST_LEDGER, 1)


@pytest.fixture(
    params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
)
def previous_vault(request, tmp_path):
    """An empty vault on the release before the per-record cost changes."""
    if request.param == "sqlite":
        url = f"sqlite:///{tmp_path / 'vault.db'}"
        command.upgrade(_alembic_config(url), _PREVIOUS)
    else:
        url = fresh_postgres_database("cost_owners")
        run_migrations(url)
        command.downgrade(_alembic_config(url), _PREVIOUS)
    engine = create_engine(url)
    yield url, engine
    engine.dispose()


def _record_period(session: Session) -> None:
    start = datetime(2026, 6, 1)
    session.add(
        ExpensePeriod(
            reference="Workshop rent",
            currency="EUR",
            currency_exponent=2,
            starts_at=start,
            ends_at=datetime(2026, 7, 1),
            effective_at=start,
            created_at=start,
            actor_id=build_user(session).id,
            calculation_version=1,
            total_micros=250_000_000,
        )
    )
    session.commit()


def _pending(session: Session) -> dict[tuple[AnalyticsFactKind, int], int]:
    return {
        (change.fact_kind, change.subject_id): change.revision - change.applied_revision
        for change in session.exec(select(AnalyticsChange)).all()
        if change.fact_kind.startswith("cost_")
        and change.applied_revision < change.revision
    }


class TestCostChangeOwnersMigration:
    def test_requests_one_full_pass_for_recorded_costs(self, previous_vault):
        url, engine = previous_vault
        with orm_writable(engine), Session(engine) as session:
            _record_period(session)

        run_migrations(url)

        with Session(engine) as session:
            assert _pending(session) == {_FULL_PASS: 1}

    def test_requests_nothing_for_a_vault_without_costs(self, previous_vault):
        url, engine = previous_vault

        run_migrations(url)

        with Session(engine) as session:
            assert _pending(session) == {}

    def test_keeps_a_change_the_previous_release_left_pending(self, previous_vault):
        url, engine = previous_vault
        with orm_writable(engine), Session(engine) as session:
            _record_period(session)
            session.add(
                AnalyticsChange(
                    fact_kind=AnalyticsFactKind.COST_LEDGER,
                    subject_id=1,
                    revision=7,
                    applied_revision=5,
                )
            )
            session.commit()

        run_migrations(url)

        with Session(engine) as session:
            assert _pending(session) == {_FULL_PASS: 3}

    def test_still_captures_statistics_changes(self, previous_vault):
        url, engine = previous_vault
        run_migrations(url)

        with Session(engine) as session:
            printer = build_printer(session)
            key = (AnalyticsFactKind.PRINTER, printer.id)
            before = session.get_one(AnalyticsChange, key).revision
            printer.name = "Renamed"
            session.add(printer)
            session.commit()

            assert session.get_one(AnalyticsChange, key).revision == before + 1

    def test_downgrade_hands_pending_records_to_a_full_pass(self, previous_vault):
        url, engine = previous_vault
        run_migrations(url)
        with Session(engine) as session:
            record_cost_changes(session, AnalyticsFactKind.COST_ATTEMPT, [4, 9])
            record_cost_changes(session, AnalyticsFactKind.COST_LOT, [2])
            session.commit()

        command.downgrade(_alembic_config(url), _PREVIOUS)

        with Session(engine) as session:
            assert _pending(session) == {_FULL_PASS: 1}
        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO analytics_changes "
                "(fact_kind, subject_id, revision, applied_revision) "
                "VALUES ('cost_attempt', 1, 1, 0)"
            )

    def test_downgrade_requests_nothing_when_every_record_is_applied(
        self, previous_vault
    ):
        url, engine = previous_vault
        run_migrations(url)
        with Session(engine) as session:
            session.add(
                AnalyticsChange(
                    fact_kind=AnalyticsFactKind.COST_ATTEMPT,
                    subject_id=4,
                    revision=2,
                    applied_revision=2,
                )
            )
            session.commit()

        command.downgrade(_alembic_config(url), _PREVIOUS)

        with Session(engine) as session:
            assert _pending(session) == {}
