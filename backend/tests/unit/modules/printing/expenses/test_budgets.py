"""Artifact projections quote the run once through the shared calculator."""

import pytest

from app.core.errors import OperationError
from app.modules.printing.production_costing import piece_costs
from app.schemas.production_costing import VersionedProductionEstimate


def _estimate(*, commission: str = "0.05") -> VersionedProductionEstimate:
    return VersionedProductionEstimate.model_validate(
        {
            "budget_version": 2,
            "pieces": 4,
            "print_minutes": 30,
            "materials": [{"name": "PLA", "grams": 100, "cost_per_kg": 20}],
            "pricing": {"margin_percent": 15, "tax_percent": 10},
            "printer": {
                "name": "Shop printer",
                "expenses": {
                    "acquisition_cost": 500,
                    "lifetime_hours": 1000,
                    "lifetime_maintenance": 100,
                    "power_watts": 200,
                    "electricity_per_kwh": 0.25,
                    "extra_per_hour": 1,
                    "failure_rate_percent": 20,
                },
            },
            "currency": "EUR",
            "budget": {
                "currency_exponent": 2,
                "commission_rate": commission,
                "lines": [
                    {
                        "source": "manual",
                        "scope": scope,
                        "line": line,
                        "actor_id": 1,
                        "currency": "EUR",
                        "effective_at": "2026-01-01T00:00:00Z",
                    }
                    for scope, line in [
                        (
                            "lot",
                            {
                                "kind": "fixed",
                                "category": "labor",
                                "label": "Setup",
                                "amount": "10",
                            },
                        ),
                        (
                            "attempt",
                            {
                                "kind": "fixed",
                                "category": "consumable",
                                "label": "Adhesive",
                                "amount": "1.175",
                            },
                        ),
                        (
                            "piece",
                            {
                                "kind": "unit",
                                "category": "packaging",
                                "label": "Bag",
                                "unit_price": "0.25",
                                "quantity": "1",
                                "unit": "bag",
                                "indivisible": True,
                            },
                        ),
                    ]
                ],
            },
        }
    )


class TestBudgets:
    def test_budget_prices_once(
        self,
    ) -> None:
        costs = piece_costs(_estimate())

        expected = {
            "repeatable": "4.000000",
            "attempt_expenses": "1.175000",
            "lot_expenses": "10.000000",
            "piece_expenses": "1.000000",
            "failure_provision": "1.000000",
            "base_cost": "16.000000",
            "cost_per_piece": "4.000000",
            "price_before_tax": "20.000000",
            "commission": "1.000000",
            "margin": "3.000000",
            "tax": "2.000000",
            "final_price": "22.000000",
            "line_amounts": ["10.000000", "1.175000", "1.000000"],
        }
        assert costs.budget.model_dump(mode="json") == expected
        assert costs.reprints == 0.25
        assert costs.production == 4.0
        assert costs.final_price == 5.5

    def test_budget_rejects_full_margin_plus_commission(
        self,
    ) -> None:
        with pytest.raises(OperationError, match="artifact_budget_pricing_invalid"):
            piece_costs(_estimate(commission="0.85"))

    def test_legacy_job_rates_keep_unknown_power(
        self,
    ) -> None:
        from app.schemas.production_costing import JobCostRates

        old_rates = JobCostRates(
            currency="EUR",
            machine_per_hour=1.65,
            material_per_kg=None,
            slicer_seconds=1800,
            slicer_grams=None,
        )

        assert old_rates.power_watts is None
        assert old_rates.electricity_per_hour is None


def _with_first_line(**changes: object) -> VersionedProductionEstimate:
    data = _estimate().model_dump(mode="json")
    data["budget"]["lines"][0].update(changes)
    return VersionedProductionEstimate.model_validate(data)


class TestBudgetRefusals:
    def test_refuses_a_line_in_another_currency(self) -> None:
        with pytest.raises(OperationError, match="expense_currency_mismatch"):
            piece_costs(_with_first_line(currency="USD"))

    @pytest.mark.parametrize("scope", ["shipment", "period"])
    def test_refuses_a_line_outside_the_run(self, scope: str) -> None:
        with pytest.raises(OperationError, match="expense_scope_mismatch"):
            piece_costs(_with_first_line(scope=scope))

    def test_refuses_an_amount_beyond_the_technical_range(self) -> None:
        estimate = _with_first_line(
            line={
                "kind": "fixed",
                "category": "labor",
                "label": "Setup",
                "amount": "9223372036854",
            }
        )

        with pytest.raises(OperationError, match="artifact_budget_amount_invalid"):
            piece_costs(estimate)
