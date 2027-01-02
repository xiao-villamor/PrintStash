"""The public management report and export over SQL."""

import csv
import json
from datetime import timedelta
from decimal import Decimal
from io import BytesIO, StringIO
from typing import Any
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, delete, select

from app.db.models import User
from app.db.models.attempt_receipts import AttemptSettlement
from app.db.models.energy import (
    EnergyBinding,
    EnergyConnection,
    EnergyProvider,
    EnergyReading,
    Quantity,
)
from app.db.models.expense_catalog import ExpenseCategory
from app.db.models.production_attempts import MaterialExtractionState, ProductionAttempt
from app.db.models.shipments import ShipmentAction
from app.db.models.types import PrintJobState
from app.modules.printing.expenses import (
    attempt_receipts,
    catalog,
    jobs,
    lots,
    shipments,
)
from app.modules.printing.expenses.reporting import export as exporting
from app.modules.printing.expenses.reporting import read as reading
from app.schemas.cost_lots import LotClose, LotDraft, LotOutputConfirm
from app.schemas.expense_catalog import ExpensePeriodCreate
from app.schemas.expenses import FixedExpense, ShipmentDraft, ShipmentItem
from app.schemas.shipments import (
    CreditShipment,
    MonetaryCorrection,
    PhysicalReturn,
    ReturnShipment,
    ShipmentConfirmation,
)
from tests.factories.cost_reports import (
    CUT,
    END,
    START,
    MakeAttempt,
    SaveReceipt,
)
from tests.factories.cost_reports import (
    admin as admin,
)
from tests.factories.cost_reports import (
    make_attempt as make_attempt,
)
from tests.factories.cost_reports import (
    save_receipt as save_receipt,
)
from tests.factories.identity import bearer

BASE = "/api/v1/cost-reports"
PARAMS = {
    "start": START.isoformat(),
    "end": END.isoformat(),
    "as_of": CUT.isoformat(),
    "currency": "EUR",
}


@pytest.fixture
def headers(admin: User) -> dict[str, str]:
    return bearer(admin)


def _table(archive: ZipFile, name: str) -> list[dict[str, str]]:
    return list(csv.DictReader(StringIO(archive.read(name).decode())))


def _archive(
    client: TestClient, headers: dict[str, str], params: dict[str, str] = PARAMS
) -> ZipFile:
    response = client.get(BASE + "/export", params=params, headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    return ZipFile(BytesIO(response.content))


def _expense(category: ExpenseCategory, amount: str) -> FixedExpense:
    return FixedExpense(
        kind="fixed", category=category, label="=PRIVATE_LINE", amount=Decimal(amount)
    )


def _close_lot(
    db: Session, actor: User, attempt_ids: tuple[int, ...], units: int
) -> int:
    lot = lots.create(
        db,
        actor,
        LotDraft(
            reference="=PRIVATE_LOT",
            currency="EUR",
            attempt_ids=attempt_ids,
            lot_lines=(_expense(ExpenseCategory.LABOR, "1"),),
        ),
        "lot-create",
    )
    preview = lots.preview(db, actor, lot.id)
    lots.confirm_output(
        db,
        actor,
        lot.id,
        LotOutputConfirm(
            version=preview.version,
            preview_hash=preview.preview_hash,
            produced_units=units,
            accepted_units=units,
        ),
        "lot-output",
    )
    preview = lots.preview(db, actor, lot.id)
    closed = lots.close(
        db,
        actor,
        lot.id,
        LotClose(
            version=preview.version,
            preview_hash=preview.preview_hash,
        ),
        "lot-close",
    )
    return closed.id


def _dispatch(db: Session, actor: User, lot_id: int, suffix: int) -> int:
    shipment = shipments.execute(
        db,
        actor,
        ShipmentAction.CREATE,
        None,
        ShipmentDraft(
            currency="EUR",
            reference="=PRIVATE_DESTINATION",
            items=(ShipmentItem(lot_id=lot_id, quantity=1),),
            lines=(
                _expense(ExpenseCategory.PACKAGING, "0.5"),
                _expense(ExpenseCategory.SHIPPING, "1.01"),
            ),
        ),
        f"create-{suffix}",
    )
    for action in (ShipmentAction.RESERVE, ShipmentAction.DISPATCH):
        preview = shipments.preview(db, actor, shipment.id)
        shipment = shipments.execute(
            db,
            actor,
            action,
            shipment.id,
            ShipmentConfirmation(
                version=preview.version,
                preview_hash=preview.preview_hash,
            ),
            action.value,
        )
    return shipment.id


@pytest.fixture
def dispatched(
    db_session: Session,
    admin: User,
    make_attempt: MakeAttempt,
    save_receipt: SaveReceipt,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[int, int, int]:
    failed = make_attempt(state=PrintJobState.FAILED)
    complete = make_attempt()
    save_receipt(failed, material="2", mwh=1_000_000)
    save_receipt(
        complete,
        material="3",
        machine="2",
        mwh=2_000_000,
        lines=[_expense(ExpenseCategory.CONSUMABLE, "1")],
    )
    for owner in (lots, shipments, catalog):
        monkeypatch.setattr(owner, "utcnow", lambda: START.replace(tzinfo=None))
    lot_id = _close_lot(db_session, admin, (failed, complete), 2)
    first = _dispatch(db_session, admin, lot_id, 1)
    second = _dispatch(db_session, admin, lot_id, 2)
    return lot_id, first, second


@pytest.fixture
def meter_reading(db_session: Session) -> None:
    meter = EnergyConnection(name="PRIVATE", provider=EnergyProvider.HOME_ASSISTANT)
    db_session.add(meter)
    db_session.flush()
    assert meter.id is not None
    binding = EnergyBinding(
        connection_id=meter.id,
        connection_version=1,
        printer_id=None,
        physical_id="PRIVATE",
        energy_entity="sensor.PRIVATE",
        started_at=START,
    )
    db_session.add(binding)
    db_session.flush()
    assert binding.id is not None
    db_session.add(
        EnergyReading(
            binding_id=binding.id,
            quantity=Quantity.ENERGY,
            observed_at=START,
            received_at=START,
            source_key="=PRIVATE_SENSOR",
            value=100,
            unit="Wh",
        )
    )
    db_session.commit()


class TestCostReports:
    @pytest.mark.parametrize("suffix", ["", "/export"])
    def test_authority_is_rechecked(
        self,
        client: TestClient,
        suffix: str,
        db_session: Session,
        admin: User,
        headers: dict[str, str],
    ) -> None:
        url = BASE + suffix
        assert client.get(url, params=PARAMS, headers=headers).status_code == 200
        admin.is_superuser = False
        db_session.add(admin)
        db_session.commit()
        assert client.get(url, params=PARAMS, headers=headers).status_code == 403
        assert client.get(url, params=PARAMS).status_code == 401

    @pytest.mark.parametrize(
        "change",
        [
            {"timezone": "Not/AZone"},
            {"currency": "usd"},
            {"start": "2026-03-28T00:00:00"},
            {"end": START.isoformat()},
            {"end": (END + timedelta(days=100)).isoformat()},
            {"as_of": "2100-01-01T00:00:00Z"},
        ],
    )
    def test_rejects_invalid_filters(
        self,
        client: TestClient,
        headers: dict[str, str],
        change: dict[str, str],
    ) -> None:
        assert (
            client.get(BASE, params=PARAMS | change, headers=headers).status_code == 422
        )

    def test_rejects_oversize(
        self,
        client: TestClient,
        headers: dict[str, str],
        make_attempt: MakeAttempt,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(reading, "MAX_SOURCE_ROWS", 2)
        make_attempt()
        make_attempt()
        assert client.get(BASE, params=PARAMS, headers=headers).status_code == 200
        make_attempt()
        for path in (BASE, BASE + "/export"):
            response = client.get(path, params=PARAMS, headers=headers)
            assert response.status_code == 413
            assert response.json() == {
                "detail": "cost_report_source_limit",
                "capacity": {"limit": 2},
            }

    def test_zero_survives_export(
        self,
        client: TestClient,
        headers: dict[str, str],
        make_attempt: MakeAttempt,
        save_receipt: SaveReceipt,
    ) -> None:
        free = make_attempt()
        pending = make_attempt()
        save_receipt(free)
        response = client.get(BASE, params=PARAMS, headers=headers)
        assert response.headers["cache-control"] == "private, no-store"
        totals = response.json()["totals"]["attempts"]
        assert Decimal(totals["known_cost"]) == 0
        assert totals["cost_coverage"] == {"n": 1, "eligible": 2}
        assert totals["energy"]["complete_kwh"] is None
        with _archive(client, headers) as archive:
            attempts = {
                int(item["attempt_id"]): item
                for item in _table(archive, "attempts.csv")
            }
            assert Decimal(attempts[free]["energy_kwh"]) == 0
            assert Decimal(attempts[free]["complete_cost"]) == 0
            assert attempts[pending]["energy_kwh"] == ""
            assert attempts[pending]["complete_cost"] == ""

    def test_material_total_matches_the_exported_entries(
        self,
        client: TestClient,
        headers: dict[str, str],
        make_attempt: MakeAttempt,
        save_receipt: SaveReceipt,
    ) -> None:
        free, priced, pending = make_attempt(), make_attempt(), make_attempt()
        failed = make_attempt(state=PrintJobState.FAILED)
        save_receipt(free)
        save_receipt(priced, material="2.50", machine="1")
        save_receipt(failed, material="9")

        totals = client.get(BASE, params=PARAMS, headers=headers).json()["totals"]
        with _archive(client, headers) as archive:
            entries = _table(archive, "entries.csv")
            attempts = {
                int(row["attempt_id"]): row["material_cost"]
                for row in _table(archive, "attempts.csv")
            }

        completed = totals["by_outcome"]["completed"]
        assert completed["material_coverage"] == {"n": 2, "eligible": 3}
        assert Decimal(completed["material_cost"]) == sum(
            Decimal(row["technical_amount"])
            for row in entries
            if row["category"] == "material" and int(row["owner_id"]) != failed
        )
        assert Decimal(attempts[free]) == 0
        assert Decimal(attempts[priced]) == Decimal("2.5")
        assert attempts[pending] == ""

    def test_material_without_a_receipt_stays_unknown(
        self,
        client: TestClient,
        headers: dict[str, str],
        make_attempt: MakeAttempt,
    ) -> None:
        make_attempt()

        totals = client.get(BASE, params=PARAMS, headers=headers).json()["totals"]

        assert totals["attempts"]["material_cost"] is None
        assert totals["attempts"]["material_coverage"] == {"n": 0, "eligible": 1}

    def test_two_destinations_reconcile(
        self,
        client: TestClient,
        headers: dict[str, str],
        dispatched: tuple[int, int, int],
    ) -> None:
        filters = {key: value for key, value in PARAMS.items() if key != "as_of"}
        response = client.get(BASE, headers=headers, params=filters)
        assert response.status_code == 200, response.text
        summary = response.json()
        lot, first, second = dispatched
        totals = summary["totals"]
        assert Decimal(totals["attempts"]["energy"]["complete_kwh"]) == 3
        assert Decimal(totals["manufacturing"]["technical_cost"]) == 9
        assert Decimal(totals["manufacturing"]["failed_attempt_cost"]) == 2
        assert Decimal(totals["delivered"]["posted_cost"]) == Decimal("12.02")
        assert Decimal(totals["delivered"]["by_category"]["shipping"]) == Decimal(
            "2.02"
        )
        assert [item["shipment_id"] for item in summary["shipments"]] == [first, second]
        assert [item["lot_id"] for item in summary["lots"]] == [lot]
        with _archive(
            client, headers, filters | {"as_of": summary["cut"]["as_of"]}
        ) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            assert manifest["totals"] == totals
            assert manifest["cut"] == summary["cut"]
            rows = _table(archive, "positions.csv")
            assert sum(Decimal(row["posted_amount"]) for row in rows) == Decimal(
                "12.02"
            )
            assert {row["lot_id"] for row in rows} == {str(lot)}
            entries = _table(archive, "entries.csv")
            assert sum(Decimal(row["technical_amount"]) for row in entries) == Decimal(
                "12.02"
            )
            assert all(
                b"PRIVATE" not in archive.read(name) for name in archive.namelist()
            )

    def test_effective_credit_does_not_rewrite_dispatch(
        self,
        client: TestClient,
        headers: dict[str, str],
        dispatched: tuple[int, int, int],
        db_session: Session,
        admin: User,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        lot, first, _ = dispatched
        effective = START + timedelta(days=1, microseconds=1)
        monkeypatch.setattr(shipments, "utcnow", lambda: effective.replace(tzinfo=None))
        credit = MonetaryCorrection.model_validate(
            {
                "kind": "credit",
                "reason": "=PRIVATE_CREDIT",
                "credits": [
                    {
                        "line_id": 2,
                        "positions": [{"lot_id": lot, "start": 1, "end": 2}],
                        "amount": "0.50",
                    }
                ],
            }
        )
        preview = shipments.preview(db_session, admin, first, credit)
        shipments.execute(
            db_session,
            admin,
            ShipmentAction.CREDIT,
            first,
            CreditShipment(
                **credit.model_dump(),
                version=preview.version,
                preview_hash=preview.preview_hash,
            ),
            "credit",
        )
        params = PARAMS | {"start": (effective - timedelta(microseconds=1)).isoformat()}
        data = client.get(BASE, params=params, headers=headers).json()
        assert Decimal(data["totals"]["adjustments"]["posted_amount"]) == Decimal(
            "-0.50"
        )
        assert data["totals"]["delivered"]["posted_cost"] is None
        assert data["adjustments"][0]["shipment_id"] == first
        with _archive(client, headers, params) as archive:
            rows = _table(archive, "positions.csv")
            assert [Decimal(row["posted_amount"]) for row in rows] == [Decimal("-0.50")]
            entries = _table(archive, "entries.csv")
            assert [
                (row["owner_id"], row["revision"], row["line_id"]) for row in entries
            ] == [
                (rows[0]["shipment_id"], rows[0]["revision"], rows[0]["entry_line_id"])
            ]
            assert entries[0]["source_line_id"] == rows[0]["line_id"] == "2"

    def test_period_expense_keeps_its_own_basis(
        self,
        client: TestClient,
        headers: dict[str, str],
        db_session: Session,
        admin: User,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(catalog, "utcnow", lambda: START.replace(tzinfo=None))
        period = catalog.create_period(
            db_session,
            admin,
            ExpensePeriodCreate.model_validate(
                {
                    "reference": "=PRIVATE_REFERENCE",
                    "currency": "EUR",
                    "starts_at": START,
                    "ends_at": END,
                    "effective_at": START + timedelta(days=1),
                    "lines": [
                        {
                            "source": "manual",
                            "scope": "period",
                            "line": _expense(
                                ExpenseCategory.OVERHEAD, "14"
                            ).model_dump(),
                        }
                    ],
                }
            ),
            "period",
        )
        data: dict[str, Any] = client.get(BASE, params=PARAMS, headers=headers).json()
        assert Decimal(data["totals"]["period_expenses"]["technical_amount"]) == 14
        assert data["totals"]["delivered"]["posted_cost"] is None
        assert data["periods"][0]["period_id"] == period.id

    def test_purge_preserves_frozen_totals(
        self,
        client: TestClient,
        headers: dict[str, str],
        db_session: Session,
        meter_reading: None,
        make_attempt: MakeAttempt,
        save_receipt: SaveReceipt,
    ) -> None:
        attempt = make_attempt()
        save_receipt(attempt, mwh=1_000_000)
        with _archive(client, headers) as archive:
            before = json.loads(archive.read("manifest.json"))
            rows = _table(archive, "readings.csv")
            assert [row["unit"] for row in rows] == ["mWh"]
            assert b"PRIVATE" not in archive.read("readings.csv")
        db_session.exec(delete(EnergyReading))
        db_session.commit()
        with _archive(client, headers) as archive:
            after = json.loads(archive.read("manifest.json"))
            assert before["totals"] == after["totals"]
            assert after["rows"]["readings.csv"] == 0

    def test_reading_limit_only_affects_export(
        self,
        client: TestClient,
        headers: dict[str, str],
        meter_reading: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(reading, "MAX_READINGS", 0)
        assert client.get(BASE, params=PARAMS, headers=headers).status_code == 200
        response = client.get(BASE + "/export", params=PARAMS, headers=headers)
        assert response.status_code == 413
        assert response.json()["detail"] == "cost_report_reading_limit"

    def test_rejects_oversize_detail(
        self,
        client: TestClient,
        headers: dict[str, str],
        make_attempt: MakeAttempt,
        save_receipt: SaveReceipt,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        save_receipt(make_attempt())
        monkeypatch.setattr(reading, "MAX_DETAIL_ROWS", 2)
        response = client.get(BASE, params=PARAMS, headers=headers)
        assert response.status_code == 413
        assert response.json()["detail"] == "cost_report_detail_limit"

    def test_rejects_oversize_bundle(
        self,
        client: TestClient,
        headers: dict[str, str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(exporting, "MAX_EXPORT_BYTES", 1)
        response = client.get(BASE + "/export", params=PARAMS, headers=headers)
        assert response.status_code == 413
        assert response.json()["detail"] == "cost_report_export_bytes"

    def test_return_counts_restocked_positions_once(
        self,
        client: TestClient,
        headers: dict[str, str],
        dispatched: tuple[int, int, int],
        db_session: Session,
        admin: User,
    ) -> None:
        lot, first, _ = dispatched
        ranges = [{"lot_id": lot, "start": 1, "end": 2}]
        returned = PhysicalReturn.model_validate(
            {
                "kind": "return",
                "reason": "Restocked",
                "returned": ranges,
                "restocked": ranges,
            }
        )
        preview = shipments.preview(db_session, admin, first, returned)
        shipments.execute(
            db_session,
            admin,
            ShipmentAction.RETURN,
            first,
            ReturnShipment(
                **returned.model_dump(),
                version=preview.version,
                preview_hash=preview.preview_hash,
            ),
            "return",
        )
        with _archive(client, headers) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            assert Decimal(manifest["totals"]["returned_units"]) == 1
            assert Decimal(manifest["totals"]["restocked_units"]) == 1
            assert manifest["totals"]["adjustments"]["posted_amount"] is None
            rows = [
                row
                for row in _table(archive, "positions.csv")
                if row["kind"] == "return"
            ]
            assert [(row["start"], row["end"], row["restocked"]) for row in rows] == [
                ("1", "2", "true")
            ]

    def test_an_unexplained_end_is_reported_as_unknown(
        self,
        client: TestClient,
        headers: dict[str, str],
        make_attempt: MakeAttempt,
        save_receipt: SaveReceipt,
    ) -> None:
        failed = make_attempt(state=PrintJobState.FAILED)
        unexplained = make_attempt(
            state=PrintJobState.FAILED, error="print_end_unexplained"
        )
        save_receipt(failed, material="2")
        save_receipt(unexplained, material="3")

        report = client.get(BASE, params=PARAMS, headers=headers).json()
        with _archive(client, headers) as archive:
            exported = {
                int(row["attempt_id"]): row["state"]
                for row in _table(archive, "attempts.csv")
            }

        groups = report["totals"]["by_outcome"]
        assert Decimal(groups["failed"]["known_cost"]) == 2
        assert Decimal(groups["unknown"]["known_cost"]) == 3
        assert Decimal(report["totals"]["attempts"]["known_cost"]) == 5
        assert exported == {failed: "failed", unexplained: "unknown"}

    def test_an_unexplained_end_is_no_loss_of_its_lot(
        self,
        client: TestClient,
        headers: dict[str, str],
        db_session: Session,
        admin: User,
        make_attempt: MakeAttempt,
        save_receipt: SaveReceipt,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(lots, "utcnow", lambda: START.replace(tzinfo=None))
        failed = make_attempt(state=PrintJobState.FAILED)
        unexplained = make_attempt(
            state=PrintJobState.FAILED, error="print_end_unexplained"
        )
        save_receipt(failed, material="2")
        save_receipt(unexplained, material="3")
        _close_lot(db_session, admin, (failed, unexplained), 1)

        totals = client.get(BASE, params=PARAMS, headers=headers).json()["totals"]

        manufacturing = totals["manufacturing"]
        assert manufacturing["failed_attempt_count"] == 1
        assert Decimal(manufacturing["failed_attempt_cost"]) == 2
        assert Decimal(manufacturing["technical_cost"]) == 6

    def test_empty_loss_lot_keeps_its_cost(
        self,
        client: TestClient,
        headers: dict[str, str],
        db_session: Session,
        admin: User,
        make_attempt: MakeAttempt,
        save_receipt: SaveReceipt,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(lots, "utcnow", lambda: START.replace(tzinfo=None))
        failed = make_attempt(state=PrintJobState.FAILED)
        save_receipt(failed, material="2")
        _close_lot(db_session, admin, (failed,), 0)
        data = client.get(BASE, params=PARAMS, headers=headers).json()["totals"]
        assert Decimal(data["manufacturing"]["loss_lot_cost"]) == 3
        assert data["manufacturing"]["loss_lot_count"] == 1
        assert data["manufacturing"]["kwh_per_accepted_unit"] is None
        assert data["delivered"]["posted_cost"] is None

    def test_spreadsheet_formula_is_escaped(
        self,
        client: TestClient,
        headers: dict[str, str],
        db_session: Session,
        meter_reading: None,
    ) -> None:
        reading_row = db_session.exec(select(EnergyReading)).one()
        reading_row.unit = " =1+1"
        db_session.commit()
        with _archive(client, headers) as archive:
            assert _table(archive, "readings.csv")[0]["origin_unit"] == "' =1+1"

    def test_unavailable_revision_survives_in_report(
        self,
        client: TestClient,
        headers: dict[str, str],
        db_session: Session,
        make_attempt: MakeAttempt,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        identity = make_attempt()
        row = db_session.get(ProductionAttempt, identity)
        assert row is not None and row.job_id is None
        row.material_extraction_state = MaterialExtractionState.REVIEW
        row.gcode_material_evidence = {"review_reason": "revision_unavailable"}
        db_session.add(AttemptSettlement(attempt_id=identity, due_at=START))
        db_session.commit()
        monkeypatch.setattr(
            attempt_receipts, "utcnow", lambda: START.replace(tzinfo=None)
        )
        jobs.settle(db_session, identity)
        db_session.commit()
        response = client.get(BASE, params=PARAMS, headers=headers)
        assert response.status_code == 200, response.text
        (attempt,) = response.json()["attempts"]
        assert "material_source_unavailable" in attempt["missing"]
        with _archive(client, headers) as archive:
            (entry,) = _table(archive, "attempts.csv")
            assert "material_source_unavailable" in entry["missing"].split("|")
            assert entry["complete_cost"] == ""
