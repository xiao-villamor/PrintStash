"""The electricity charge stays separate from known machine costs."""

from decimal import Decimal

import pytest

from app.core.errors import OperationError
from app.db.models.expense_catalog import ExpenseCategory
from app.db.models.production_attempts import ProductionAttempt, ProductionAttemptSource
from app.db.models.types import PrintJobState
from app.modules.printing.expenses.attempt_costs import compose_attempt
from app.schemas.attempt_receipts import ManualAmounts
from app.schemas.expenses import FixedExpense


@pytest.fixture
def attempt() -> ProductionAttempt:
    return ProductionAttempt(
        id=1,
        historical_job_id=1,
        ordinal=1,
        file_id=1,
        model_id=1,
        remote_filename="plate.gcode",
        source=ProductionAttemptSource.VAULT,
        state=PrintJobState.COMPLETED,
        progress=1,
        actual_duration_s=1800,
        filament_used_g=10,
        production_rates={
            "currency": "EUR",
            "machine_per_hour": 1.65,
            "electricity_per_hour": 0.05,
            "electricity_per_kwh": 0.25,
            "material_per_kg": 20,
            "slicer_seconds": None,
            "slicer_grams": None,
        },
    )


class TestAttemptCosts:
    def test_replaces_hourly_electricity(self, attempt: ProductionAttempt) -> None:
        result = compose_attempt(attempt, 400000, energy_estimated=False)
        assert result.breakdown["machine"] == "0.800000"
        assert result.breakdown["electricity"] == "0.100000"
        assert result.total_micros == 1100000
        assert not result.estimated

    def test_keeps_energy_without_duration(self, attempt: ProductionAttempt) -> None:
        attempt.actual_duration_s = None
        result = compose_attempt(attempt, 400000, energy_estimated=False)
        assert result.breakdown["electricity"] == "0.100000"
        assert result.missing == ("machine",)
        assert result.total_micros is None

    def test_preserves_legacy_combination(self, attempt: ProductionAttempt) -> None:
        assert attempt.production_rates is not None
        del attempt.production_rates["electricity_per_hour"]
        attempt.production_cost = {
            "currency": "EUR",
            "material": 0.20,
            "machine": 1.50,
            "estimated": False,
            "total": 1.70,
        }
        result = compose_attempt(attempt, 400000, energy_estimated=False)
        assert result.breakdown["combined_machine"]
        assert result.breakdown["electricity"] is None
        assert result.total_micros == 1700000

    def test_accepts_free_tariff(self, attempt: ProductionAttempt) -> None:
        assert attempt.production_rates is not None
        attempt.production_rates["electricity_per_kwh"] = 0
        result = compose_attempt(attempt, 400000, energy_estimated=False)
        assert result.breakdown["electricity"] == "0.000000"

    def test_requires_currency(self, attempt: ProductionAttempt) -> None:
        attempt.production_rates = None
        result = compose_attempt(attempt, 400000, energy_estimated=False)
        assert "currency" in result.missing
        assert result.total_micros is None

    def test_fences_currency(self, attempt: ProductionAttempt) -> None:
        with pytest.raises(OperationError, match="currency_mismatch"):
            compose_attempt(
                attempt,
                400000,
                energy_estimated=False,
                manual=ManualAmounts(currency="USD"),
            )

    def test_manual_components_with_extras(self, attempt: ProductionAttempt) -> None:
        attempt.production_rates = None
        result = compose_attempt(
            attempt,
            None,
            energy_estimated=False,
            manual=ManualAmounts(
                currency="EUR",
                material=Decimal("3"),
                machine=Decimal("2"),
                electricity=Decimal("0"),
            ),
            lines=[
                FixedExpense(
                    kind="fixed",
                    category=ExpenseCategory.CONSUMABLE,
                    label="Glue",
                    amount=Decimal("0.32"),
                )
            ],
        )
        assert result.total_micros == 5320000

    def test_failed_attempt_does_not_consume_whole_plate(
        self,
        attempt: ProductionAttempt,
    ) -> None:
        attempt.filament_used_g = None
        attempt.state = PrintJobState.FAILED
        assert attempt.production_rates is not None
        attempt.production_rates["slicer_grams"] = 250
        result = compose_attempt(attempt, 400000, energy_estimated=False)
        assert "material" in result.missing

    def test_unknown_subtotal_is_distinct_from_confirmed_zero(
        self,
        attempt: ProductionAttempt,
    ) -> None:
        attempt.actual_duration_s = None
        attempt.filament_used_g = None
        result = compose_attempt(attempt, None, energy_estimated=False)
        assert result.breakdown["subtotal"] is None
        attempt.filament_used_g = 0
        known = compose_attempt(attempt, None, energy_estimated=False)
        assert known.breakdown["subtotal"] == "0.000000"
