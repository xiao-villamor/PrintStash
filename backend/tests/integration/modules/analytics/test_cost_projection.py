"""Financial facts through the real DuckDB rebuild and committed SQL sources."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlmodel import Session, select

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import AnalyticsProjectionState, JobKind, User
from app.db.models.attempt_receipts import AttemptReceipt, ReceiptState
from app.db.models.energy import (
    EnergyBinding,
    EnergyConnection,
    EnergyProvider,
    EnergyReading,
    Quantity,
)
from app.db.models.expense_catalog import ExpenseCategory
from app.db.models.production_attempts import ProductionAttempt, ProductionAttemptSource
from app.db.models.shipments import ShipmentAction
from app.db.models.types import PrintJobState
from app.modules.analytics.duckdb_projection import (
    connect,
    projection_matches,
    rebuild_print_projection,
    refresh_cost_projection,
)
from app.modules.printing.energy.retention import compact
from app.modules.printing.expenses import catalog, lots, shipments
from app.modules.printing.expenses.reporting.read import read
from app.modules.work import nudge
from app.schemas.cost_lots import LotClose, LotDraft, LotOutputConfirm
from app.schemas.cost_reports import CostReportQuery
from app.schemas.expense_catalog import ExpensePeriodCreate
from app.schemas.expenses import FixedExpense, ShipmentDraft, ShipmentItem
from app.schemas.shipments import (
    CreditShipment,
    MonetaryCorrection,
    PhysicalReturn,
    ReturnShipment,
    ShipmentConfirmation,
)
from tests.factories import build_user
from tests.factories.protocols import MakePrinter

START = datetime(2026, 3, 29)
WINDOW = timedelta(minutes=1)
PRIVATE = "DO_NOT_PROJECT_THIS_LABEL"
ENERGY_MWH = 20_000


def _expense(category: ExpenseCategory, amount: str) -> FixedExpense:
    return FixedExpense(
        kind="fixed", category=category, label=PRIVATE, amount=Decimal(amount)
    )


def _receipt(
    attempt_id: int, version: int = 1, currency: str = "EUR"
) -> AttemptReceipt:
    return AttemptReceipt(
        attempt_id=attempt_id,
        version=version,
        state=ReceiptState.CLOSED,
        command_key=f"test-{version}",
        command_hash="synthetic",
        created_at=START + version * WINDOW,
        currency=currency,
        total_micros=6_000_000,
        energy_mwh=ENERGY_MWH,
        snapshot={
            "attempt_id": attempt_id,
            "version": version,
            "state": "closed",
            "currency": currency,
            "total": "6",
            "estimated": False,
            "missing": [],
            "breakdown": {
                "subtotal": "6",
                "material": "3",
                "machine": "2",
                "electricity": "0",
                "lines": [{"category": "consumable", "total": "1", "label": PRIVATE}],
            },
            "energy": {
                "source": "measured_counter",
                "energy_mwh": ENERGY_MWH,
                "requires_review": False,
                "evidence": {"counter": {"covered_microseconds": 60_000_000}},
            },
            "manual": {},
            "lines": [],
            "reason": PRIVATE,
            "preview_hash": "synthetic",
        },
    )


@pytest.fixture
def attempt_id(db_session: Session, make_printer: MakePrinter) -> int:
    printer = make_printer()
    attempt = ProductionAttempt(
        historical_job_id=1,
        ordinal=1,
        file_id=1,
        model_id=1,
        printer_id=printer.id,
        remote_filename=PRIVATE,
        source=ProductionAttemptSource.MANUAL,
        state=PrintJobState.COMPLETED,
        progress=1,
        started_at=START,
        finished_at=START + WINDOW,
        created_at=START,
    )
    db_session.add(attempt)
    db_session.flush()
    assert attempt.id is not None
    attempt_id = attempt.id
    db_session.add(_receipt(attempt_id))
    db_session.commit()
    return attempt_id


def _dispatch(session: Session, actor: User, lot_id: int, quantity: int) -> int:
    shipment = shipments.execute(
        session,
        actor,
        ShipmentAction.CREATE,
        None,
        ShipmentDraft(
            currency="EUR",
            reference=PRIVATE,
            items=(ShipmentItem(lot_id=lot_id, quantity=quantity),),
            lines=(
                _expense(ExpenseCategory.PACKAGING, "0.5"),
                _expense(ExpenseCategory.SHIPPING, "1.01"),
            ),
        ),
        f"create-{quantity}",
    )
    for action in (ShipmentAction.RESERVE, ShipmentAction.DISPATCH):
        preview = shipments.preview(session, actor, shipment.id)
        shipment = shipments.execute(
            session,
            actor,
            action,
            shipment.id,
            ShipmentConfirmation(
                version=preview.version, preview_hash=preview.preview_hash
            ),
            action.value,
        )
    return shipment.id


@pytest.fixture
def delivered(
    db_session: Session,
    attempt_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[User, int, int]:
    actor = build_user(db_session, superuser=True)
    db_session.commit()
    for owner in (lots, shipments):
        monkeypatch.setattr(owner, "utcnow", lambda: START + 2 * WINDOW)
    lot = lots.create(
        db_session,
        actor,
        LotDraft(
            reference=PRIVATE,
            currency="EUR",
            attempt_ids=(attempt_id,),
            lot_lines=(_expense(ExpenseCategory.LABOR, "1"),),
        ),
        "create-lot",
    )
    preview = lots.preview(db_session, actor, lot.id)
    lots.confirm_output(
        db_session,
        actor,
        lot.id,
        LotOutputConfirm(
            version=preview.version,
            preview_hash=preview.preview_hash,
            produced_units=4,
            accepted_units=4,
        ),
        "confirm-lot",
    )
    preview = lots.preview(db_session, actor, lot.id)
    lots.close(
        db_session,
        actor,
        lot.id,
        LotClose(version=preview.version, preview_hash=preview.preview_hash),
        "close-lot",
    )
    first = _dispatch(db_session, actor, lot.id, 1)
    _dispatch(db_session, actor, lot.id, 2)
    return actor, lot.id, first


def _facts(path: Path) -> tuple:
    with connect(path) as duck:
        return (
            duck.execute(
                "SELECT count(*), sum(energy_mwh) FROM cost_attempt"
            ).fetchone(),
            duck.execute(
                "SELECT sum(accepted_units), sum(total_micros) FROM cost_lot"
            ).fetchone(),
            duck.execute(
                "SELECT sum(end_position - start_position) FROM cost_shipment_range WHERE restocked IS NULL"
            ).fetchone(),
            duck.execute(
                "SELECT sum(posted_amount) FROM cost_allocation WHERE kind = 'delivery'"
            ).fetchone(),
            duck.execute(
                "SELECT sum(technical_amount) FROM cost_entry WHERE kind = 'shipment'"
            ).fetchone(),
            duck.execute(
                "SELECT accepted_units - coalesce(committed, 0) FROM cost_lot "
                "LEFT JOIN (SELECT lot_id, sum(end_position - start_position) AS committed "
                "FROM cost_claim GROUP BY lot_id) USING (lot_id)"
            ).fetchone(),
        )


class TestRebuildPrintProjection:
    def test_reconciles_two_destinations(
        self, db_session: Session, delivered: tuple[User, int, int], tmp_path: Path
    ) -> None:
        admin, _, _ = delivered
        sql = read(
            db_session,
            admin,
            CostReportQuery(
                currency="EUR",
                start=START.replace(tzinfo=UTC),
                end=(START + timedelta(days=1)).replace(tzinfo=UTC),
            ),
        ).report.totals
        path = tmp_path / "report.duckdb"
        rebuild_print_projection(db_session, path)

        assert sql.attempts.energy.complete_kwh is not None
        assert sql.manufacturing.technical_cost is not None
        assert _facts(path) == (
            (
                1,
                sql.attempts.energy.complete_kwh * 1_000_000,
            ),
            (
                sql.manufacturing.accepted_units,
                sql.manufacturing.technical_cost * 1_000_000,
            ),
            (sql.delivered.units,),
            (sql.delivered.posted_cost,),
            (Decimal("3.02"),),
            (1,),
        )
        with connect(path) as duck:
            assert duck.execute(
                "SELECT count(*), count(DISTINCT line_id) FROM cost_entry WHERE kind = 'attempt'"
            ).fetchone() == (4, 4)
            duck.execute("CHECKPOINT")
        assert PRIVATE.encode() not in path.read_bytes()
        assert projection_matches(db_session, path)

    def test_rebuilds_after_reading_retention(
        self,
        db_session: Session,
        delivered: tuple[User, int, int],
        attempt_id: int,
        tmp_path: Path,
    ) -> None:
        attempt = db_session.get_one(ProductionAttempt, attempt_id)
        meter = EnergyConnection(name=PRIVATE, provider=EnergyProvider.HOME_ASSISTANT)
        db_session.add(meter)
        db_session.flush()
        assert meter.id is not None
        at = START
        binding = EnergyBinding(
            connection_id=meter.id,
            connection_version=1,
            printer_id=attempt.printer_id,
            physical_id=PRIVATE,
            energy_entity="sensor.synthetic",
            started_at=at,
        )
        db_session.add(binding)
        db_session.flush()
        assert binding.id is not None
        for index in range(2):
            observed = at + index * WINDOW
            db_session.add(
                EnergyReading(
                    binding_id=binding.id,
                    quantity=Quantity.ENERGY,
                    observed_at=observed,
                    received_at=observed,
                    source_key=str(index),
                    value=index * ENERGY_MWH,
                    unit="Wh",
                    verified_time=True,
                )
            )
        db_session.commit()
        before_receipt = db_session.exec(select(AttemptReceipt)).one().snapshot
        before = tmp_path / "before.duckdb"
        rebuild_print_projection(db_session, before)
        expected = _facts(before)
        assert (
            compact(db_session, now=START + timedelta(days=31))["readings_deleted"] == 1
        )
        db_session.commit()
        assert db_session.exec(select(AttemptReceipt)).one().snapshot == before_receipt

        after = tmp_path / "restored.duckdb"
        rebuild_print_projection(db_session, after)
        assert _facts(after) == expected
        assert projection_matches(db_session, after)
        with connect(after) as duck:
            assert duck.execute(
                "SELECT valid_mwh, printing_mwh FROM cost_meter_bucket WHERE grain = 'day'"
            ).fetchall() == [(ENERGY_MWH, ENERGY_MWH)]

    def test_projects_signed_credit(
        self,
        db_session: Session,
        delivered: tuple[User, int, int],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        admin, lot_id, shipment_id = delivered
        effective = START + 10 * WINDOW
        monkeypatch.setattr(shipments, "utcnow", lambda: effective)
        credit = MonetaryCorrection.model_validate(
            {
                "kind": "credit",
                "reason": PRIVATE,
                "credits": [
                    {
                        "line_id": 2,
                        "amount": "0.5",
                        "positions": [{"lot_id": lot_id, "start": 1, "end": 2}],
                    }
                ],
            }
        )
        preview = shipments.preview(db_session, admin, shipment_id, credit)
        issued = shipments.execute(
            db_session,
            admin,
            ShipmentAction.CREDIT,
            shipment_id,
            CreditShipment(
                **credit.model_dump(),
                version=preview.version,
                preview_hash=preview.preview_hash,
            ),
            "credit",
        )
        path = tmp_path / "credit.duckdb"
        rebuild_print_projection(db_session, path)

        with connect(path) as duck:
            assert duck.execute(
                "SELECT revision, effective_at, source_line_id, posted_amount "
                "FROM cost_allocation WHERE kind = 'credit'"
            ).fetchall() == [(issued.version, effective, 2, Decimal("-0.50"))]
            assert duck.execute(
                "SELECT sum(posted_amount) FROM cost_allocation WHERE kind = 'delivery'"
            ).fetchone() == (Decimal("8.27"),)

    def test_restock_changes_free_units(
        self,
        db_session: Session,
        delivered: tuple[User, int, int],
        tmp_path: Path,
    ) -> None:
        admin, lot_id, shipment_id = delivered
        span = {"lot_id": lot_id, "start": 1, "end": 2}
        command = PhysicalReturn.model_validate(
            {
                "kind": "return",
                "reason": PRIVATE,
                "returned": [span],
                "restocked": [span],
            }
        )
        preview = shipments.preview(db_session, admin, shipment_id, command)
        shipments.execute(
            db_session,
            admin,
            ShipmentAction.RETURN,
            shipment_id,
            ReturnShipment(
                **command.model_dump(),
                version=preview.version,
                preview_hash=preview.preview_hash,
            ),
            "return",
        )
        path = tmp_path / "restock.duckdb"
        rebuild_print_projection(db_session, path)

        assert _facts(path)[2] == (3,)
        assert _facts(path)[-1] == (2,)
        with connect(path) as duck:
            assert duck.execute(
                "SELECT lot_id, start_position, end_position FROM cost_shipment_range WHERE restocked"
            ).fetchall() == [(lot_id, 1, 2)]

    def test_projects_period_expense(self, db_session: Session, tmp_path: Path) -> None:
        actor = build_user(db_session, superuser=True)
        db_session.commit()
        effective = START + WINDOW
        period = catalog.create_period(
            db_session,
            actor,
            ExpensePeriodCreate.model_validate(
                {
                    "reference": PRIVATE,
                    "currency": "USD",
                    "starts_at": START.replace(tzinfo=UTC),
                    "ends_at": (START + timedelta(days=1)).replace(tzinfo=UTC),
                    "effective_at": effective.replace(tzinfo=UTC),
                    "lines": [
                        {
                            "source": "manual",
                            "scope": "period",
                            "line": _expense(
                                ExpenseCategory.OVERHEAD, "14.000001"
                            ).model_dump(),
                        }
                    ],
                }
            ),
            "create-period",
        )
        path = tmp_path / "period.duckdb"
        rebuild_print_projection(db_session, path)

        with connect(path) as duck:
            assert duck.execute(
                "SELECT kind, owner_id, effective_at, currency, technical_amount, posted_amount "
                "FROM cost_entry"
            ).fetchall() == [
                ("period", period.id, effective, "USD", Decimal("14.000001"), None)
            ]

    @pytest.mark.parametrize("energy", [0, None])
    def test_preserves_optional_energy(
        self,
        db_session: Session,
        attempt_id: int,
        tmp_path: Path,
        energy: int | None,
    ) -> None:
        current = db_session.exec(select(AttemptReceipt)).one()
        corrected = _receipt(attempt_id, version=2)
        corrected.previous_id = current.id
        corrected.energy_mwh = energy
        corrected.snapshot["energy"]["energy_mwh"] = energy
        db_session.add(corrected)
        db_session.commit()
        path = tmp_path / "energy.duckdb"
        rebuild_print_projection(db_session, path)

        with connect(path) as duck:
            assert duck.execute("SELECT energy_mwh FROM cost_attempt").fetchone() == (
                energy,
            )


class TestRefreshCostProjection:
    def test_refreshes_receipt_revision(
        self, db_session: Session, attempt_id: int, tmp_path: Path
    ) -> None:
        path = tmp_path / "projection.duckdb"
        rebuild_print_projection(db_session, path)
        db_session.add(_receipt(attempt_id, version=2, currency="USD"))
        db_session.commit()

        assert not projection_matches(db_session, path)
        assert refresh_cost_projection(db_session, path)
        assert not refresh_cost_projection(db_session, path)
        with connect(path) as duck:
            assert duck.execute(
                "SELECT currency, receipt_version, energy_mwh FROM cost_attempt"
            ).fetchall() == [("USD", 2, ENERGY_MWH)]
            assert duck.execute(
                "SELECT currency, revision, count(*) FROM cost_entry GROUP BY ALL"
            ).fetchall() == [("USD", 2, 4)]

    def test_refuses_uncommitted_source(
        self, db_session: Session, attempt_id: int, tmp_path: Path
    ) -> None:
        path = tmp_path / "projection.duckdb"
        rebuild_print_projection(db_session, path)
        db_session.add(_receipt(attempt_id, version=2))
        db_session.flush()
        with pytest.raises(
            RuntimeError, match="analytics_cost_requires_committed_source"
        ):
            refresh_cost_projection(db_session, path)
        db_session.rollback()
        with connect(path) as duck:
            assert duck.execute(
                "SELECT receipt_version FROM cost_attempt"
            ).fetchall() == [(1,)]

    def test_keeps_previous_projection_on_invalid_receipt(
        self, db_session: Session, attempt_id: int, tmp_path: Path
    ) -> None:
        path = tmp_path / "projection.duckdb"
        rebuild_print_projection(db_session, path)
        invalid = _receipt(attempt_id, version=2)
        invalid.snapshot = {"energy": PRIVATE}
        db_session.add(invalid)
        db_session.commit()
        with pytest.raises(RuntimeError, match="^analytics_cost_snapshot_invalid$"):
            refresh_cost_projection(db_session, path)
        with connect(path) as duck:
            assert duck.execute(
                "SELECT receipt_version FROM cost_attempt"
            ).fetchall() == [(1,)]


class TestScheduledProjectionVerification:
    def test_scheduled_verification_repairs_cost_facts(
        self,
        db_session: Session,
        attempt_id: int,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        work_engine,
    ) -> None:
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///cost.duckdb")
        )
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        path = tmp_path / "cost.duckdb"
        with connect(path) as duck:
            assert duck.execute(
                "SELECT receipt_version FROM cost_attempt"
            ).fetchone() == (1,)
        generation = db_session.get_one(AnalyticsProjectionState, 1)
        generation.verified_at = utcnow() - timedelta(days=2)
        db_session.add(_receipt(attempt_id, version=2))
        db_session.commit()

        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        with connect(path) as duck:
            assert duck.execute(
                "SELECT receipt_version FROM cost_attempt"
            ).fetchone() == (2,)

    def test_cost_outbox_refreshes_before_scheduled_verification(
        self,
        db_session: Session,
        attempt_id: int,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        work_engine,
    ) -> None:
        from app.db.models import AnalyticsFactKind
        from app.modules.analytics.outbox import invalidate_costs, pending_query

        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///cost.duckdb")
        )
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        invalidate_costs(db_session)
        db_session.rollback()
        pending = pending_query(AnalyticsFactKind.COST_LEDGER)
        assert not db_session.exec(pending).all()
        db_session.add(_receipt(attempt_id, version=2))
        invalidate_costs(db_session)
        invalidate_costs(db_session)
        db_session.commit()
        assert len(db_session.exec(pending).all()) == 1
        work_engine.drain()
        with connect(tmp_path / "cost.duckdb") as duck:
            assert duck.execute(
                "SELECT receipt_version FROM cost_attempt"
            ).fetchone() == (2,)
        assert not db_session.exec(pending).all()
