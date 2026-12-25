"""Replacing only the changed financial records leaves what a full pass would."""

from collections.abc import Iterator
from pathlib import Path
from random import Random

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, update
from sqlmodel import Session, col, select

from app.core.config import _overlay
from app.db.migrate import run_migrations
from app.db.models import (
    AnalyticsChange,
    AnalyticsFactKind,
    AnalyticsProjectionState,
    JobKind,
    PrintJob,
)
from app.db.models.attempt_receipts import AttemptReceipt
from app.db.models.production_attempts import ProductionAttempt
from app.db.models.shipments import ShipmentAction
from app.db.session import (
    SQLiteSessionFactory,
    get_session_factory,
    override_session_factory,
)
from app.db.url import normalize_database_url
from app.modules.analytics import duckdb_projection, outbox
from app.modules.analytics.duckdb_projection import (
    connect,
    projection_matches,
    refresh_cost_projection,
)
from app.modules.printing import production_attempts
from app.modules.work import nudge
from tests._statements import StatementLog
from tests.containers import fresh_postgres_database
from tests.factories.cost_history import CostHistory


@pytest.fixture
def source(request: pytest.FixtureRequest) -> Iterator[Session]:
    """The application database, on the engine the test names."""
    if request.param == "sqlite":
        yield request.getfixturevalue("db_session")
        return
    url = fresh_postgres_database("cost_owners")
    run_migrations(url)
    engine = create_engine(normalize_database_url(url))
    previous = get_session_factory()
    override_session_factory(SQLiteSessionFactory(engine))
    try:
        with Session(engine) as session:
            yield session
    finally:
        override_session_factory(previous)
        engine.dispose()


@pytest.fixture
def history(db_session: Session) -> CostHistory:
    return CostHistory(db_session)


@pytest.fixture
def path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setitem(_overlay, "data_root", tmp_path)
    monkeypatch.setitem(_overlay, "analytics_url", SecretStr("duckdb:///cost.duckdb"))
    return tmp_path / "cost.duckdb"


@pytest.fixture
def project(work_engine, path: Path):
    def run() -> None:
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

    return run


@pytest.fixture
def attempts(history: CostHistory) -> list[int]:
    """Finished prints that each have a receipt."""
    for _ in range(3):
        history.finish_print()
    ids = [
        identity
        for identity in history.session.exec(
            select(ProductionAttempt.id).order_by(col(ProductionAttempt.id))
        )
        if identity is not None
    ]
    for identity in ids:
        history.receipt(identity)
    return ids


def _pending(session: Session) -> dict[AnalyticsFactKind, list[int]]:
    return {
        kind: [change.subject_id for change in changes]
        for kind, changes in outbox.pending_cost_changes(session).items()
    }


def _forget(session: Session) -> None:
    """Start the next step from an outbox with nothing pending."""
    session.execute(
        update(AnalyticsChange).values(applied_revision=col(AnalyticsChange.revision))
    )
    session.commit()


def _receipt_versions(path: Path) -> dict[int, int]:
    with connect(path) as duck:
        return dict(
            duck.execute(
                "SELECT attempt_id, receipt_version FROM cost_attempt"
            ).fetchall()
        )


class TestReplaceCostOwners:
    @pytest.mark.parametrize(
        ("source", "seed"),
        [
            *(("sqlite", seed) for seed in range(3)),
            pytest.param("postgres", 1, marks=pytest.mark.postgres),
        ],
        indirect=["source"],
    )
    def test_equals_a_full_pass_after_any_sequence_of_changes(
        self,
        source: Session,
        path: Path,
        project,
        monkeypatch: pytest.MonkeyPatch,
        seed: int,
    ) -> None:
        # Small batches split related changes over several projection runs.
        monkeypatch.setattr(outbox, "_BATCH_SIZE", 1 + seed % 3)
        project()
        history = CostHistory(source, seed)
        order = Random(seed)
        done = dict.fromkeys(history.steps, 0)
        script: list[str] = []
        while len(script) < 42:
            rarely = [1 / (1 + times) ** 2 for times in done.values()]
            [name] = order.choices(list(done), rarely)
            if not history.steps[name]():
                continue
            done[name] += 1
            script.append(name)
            if len(script) % 6 == 0:
                project()
                assert _pending(source) == {}, script
                assert projection_matches(source, path), script
        assert all(done.values())
        ledger = source.get(AnalyticsChange, (AnalyticsFactKind.COST_LEDGER, 1))
        assert ledger is not None
        assert ledger.revision == done["purge a printer"]

    def test_moves_a_released_position_to_its_new_shipment(
        self,
        history: CostHistory,
        attempts: list[int],
        path: Path,
        project,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(outbox, "_BATCH_SIZE", 1)
        lot_id = history.lot((attempts[0],), units=1)
        later = history.shipment(lot_id, quantity=1)
        holder = history.shipment(lot_id, quantity=1)
        history.advance(ShipmentAction.RESERVE, holder)
        project()

        history.cancel_shipment(holder)
        history.advance(ShipmentAction.RESERVE, later)
        assert _pending(history.session)[AnalyticsFactKind.COST_SHIPMENT] == [later]
        assert refresh_cost_projection(
            history.session, path, {AnalyticsFactKind.COST_SHIPMENT: [later]}
        )

        with connect(path) as duck:
            assert duck.execute(
                "SELECT lot_id, start_position, shipment_id FROM cost_claim"
            ).fetchall() == [(lot_id, 1, later)]

    def test_removes_a_print_that_resumed(
        self, history: CostHistory, path: Path, project
    ) -> None:
        history.finish_print()
        project()
        assert len(_receipt_versions(path)) == 1
        job = history.session.exec(select(PrintJob)).one()
        job.state = production_attempts.PrintJobState.PRINTING
        production_attempts.record(history.session, job)
        history.session.commit()

        project()

        assert _receipt_versions(path) == {}

    def test_reports_no_change_for_a_shipment_draft(
        self, history: CostHistory, attempts: list[int], path: Path, project
    ) -> None:
        lot_id = history.lot((attempts[0],), units=1)
        project()
        before = history.session.get_one(AnalyticsProjectionState, 1).applied_generation
        history.shipment(lot_id, quantity=1)

        project()

        history.session.expire_all()
        state = history.session.get_one(AnalyticsProjectionState, 1)
        assert state.applied_generation == before
        assert _pending(history.session) == {}

    def test_reads_only_the_changed_receipt(
        self, history: CostHistory, attempts: list[int], path: Path, project
    ) -> None:
        project()
        # A full pass validates every receipt, so it refuses this one.
        history.session.execute(
            update(AttemptReceipt)
            .where(col(AttemptReceipt.attempt_id) == attempts[0])
            .values(snapshot={"unreadable": True})
        )
        history.receipt(attempts[1])

        project()

        assert _receipt_versions(path)[attempts[1]] == 2
        with pytest.raises(RuntimeError, match="^analytics_cost_snapshot_invalid$"):
            refresh_cost_projection(history.session, path)

    def test_statements_do_not_grow_with_the_batch(
        self, history: CostHistory, attempts: list[int], path: Path, project
    ) -> None:
        project()

        def statements(subjects: list[int]) -> int:
            for identity in subjects:
                history.receipt(identity)
            with StatementLog().recording() as log:
                assert refresh_cost_projection(
                    history.session, path, {AnalyticsFactKind.COST_ATTEMPT: subjects}
                )
            return log.count

        assert statements(attempts) == statements(attempts[:1])

    def test_keeps_the_previous_rows_of_an_invalid_receipt(
        self, history: CostHistory, attempts: list[int], path: Path, project
    ) -> None:
        project()
        issued = history.receipt(attempts[0])
        row = history.session.get_one(AttemptReceipt, issued.receipt_id)
        row.snapshot = {"private": "DO_NOT_REPORT"}
        history.session.commit()

        with pytest.raises(RuntimeError, match="^analytics_cost_snapshot_invalid$"):
            refresh_cost_projection(
                history.session, path, {AnalyticsFactKind.COST_ATTEMPT: [attempts[0]]}
            )

        assert _receipt_versions(path)[attempts[0]] == 1


class TestAcknowledgement:
    def test_keeps_a_receipt_issued_while_projecting(
        self,
        history: CostHistory,
        attempts: list[int],
        path: Path,
        project,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        project()
        history.receipt(attempts[0])
        seen: list[int] = []
        refresh = duckdb_projection.refresh_cost_projection

        def refresh_then_issue(session, projection, changes=None):
            changed = refresh(session, projection, changes)
            if not seen:
                history.receipt(attempts[0])
            seen.append(_receipt_versions(projection)[attempts[0]])
            return changed

        monkeypatch.setattr(
            duckdb_projection, "refresh_cost_projection", refresh_then_issue
        )
        project()

        assert seen == [2, 3]
        assert _pending(history.session) == {}
        assert projection_matches(history.session, path)

    def test_projects_again_after_a_stop_before_the_acknowledgement(
        self,
        history: CostHistory,
        attempts: list[int],
        path: Path,
        project,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        project()
        history.receipt(attempts[0])
        refresh = duckdb_projection.refresh_cost_projection

        def stop(session, projection, changes=None):
            refresh(session, projection, changes)
            raise RuntimeError("stopped")

        with monkeypatch.context() as interrupted:
            interrupted.setattr(duckdb_projection, "refresh_cost_projection", stop)
            project()
        assert _receipt_versions(path)[attempts[0]] == 2
        assert _pending(history.session) == {
            AnalyticsFactKind.COST_ATTEMPT: [attempts[0]]
        }

        monkeypatch.setattr("app.modules.analytics.jobs.idle_window", lambda *_: None)
        project()

        assert _pending(history.session) == {}
        assert projection_matches(history.session, path)

    def test_covers_owner_changes_with_a_pending_full_pass(
        self, history: CostHistory, attempts: list[int], path: Path, project
    ) -> None:
        project()
        # A change an earlier release did not record.
        history.session.execute(
            update(ProductionAttempt)
            .where(col(ProductionAttempt.id) == attempts[0])
            .values(model_id=99)
        )
        outbox.invalidate_costs(history.session)
        history.receipt(attempts[1])

        project()

        assert _pending(history.session) == {}
        assert projection_matches(history.session, path)


class TestCostWriters:
    @pytest.mark.parametrize(
        ("step", "kind"),
        [
            ("finish_print", AnalyticsFactKind.COST_ATTEMPT),
            ("import_prints", AnalyticsFactKind.COST_ATTEMPT),
            ("issue_receipt", AnalyticsFactKind.COST_ATTEMPT),
            ("close_lot", AnalyticsFactKind.COST_LOT),
            ("draft_shipment", AnalyticsFactKind.COST_SHIPMENT),
            ("add_period", AnalyticsFactKind.COST_PERIOD),
            ("compact_meter", AnalyticsFactKind.COST_METER),
            ("purge_printer", AnalyticsFactKind.COST_LEDGER),
        ],
    )
    def test_names_what_it_changed(
        self,
        history: CostHistory,
        attempts: list[int],
        step: str,
        kind: AnalyticsFactKind,
    ) -> None:
        history.lot((attempts[0],), units=1)
        _forget(history.session)

        assert getattr(history, step)()

        assert set(_pending(history.session)) == {kind}

    def test_ignores_an_observation_that_moves_no_cost_fact(
        self, history: CostHistory
    ) -> None:
        history.finish_print()
        _forget(history.session)
        job = history.session.exec(select(PrintJob)).one()
        job.progress = 0.5

        production_attempts.record(history.session, job)
        history.session.commit()

        assert _pending(history.session) == {}

    def test_records_nothing_when_the_write_rolls_back(
        self, history: CostHistory
    ) -> None:
        outbox.record_cost_changes(
            history.session, AnalyticsFactKind.COST_PERIOD, [3, 1, 3]
        )
        assert _pending(history.session) == {AnalyticsFactKind.COST_PERIOD: [1, 3]}

        history.session.rollback()

        assert _pending(history.session) == {}
