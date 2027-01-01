"""Costing adds expenses before dividing by yield and applying pricing rates."""

from datetime import timedelta

import pytest

from app.core.time import utcnow
from app.db.models import PrintJobState
from app.modules.printing.production_costing import (
    finish_job_cost,
    piece_costs,
    projected_cost,
)
from app.schemas.production_costing import (
    CostedMaterial,
    CostedPrinter,
    PricingRates,
    PrinterExpenses,
    ProductionEstimate,
)
from tests.factories import print_job_config


class TestProjectedCost:
    def test_accounts_for_each_material_used(self):
        cost = projected_cost(
            currency="USD",
            expenses=None,
            seconds=100,
            grams=10,
            cost_per_kg=30,
            extra_materials=((15, 20), (20, 10)),
        )
        assert cost.material == 0.8

    @pytest.mark.parametrize("rates", [(10, None), (None, 20)])
    def test_omits_incomplete_multi_feed_estimates(self, rates):
        cost = projected_cost(
            currency="EUR",
            expenses=None,
            seconds=100,
            grams=10,
            cost_per_kg=rates[0],
            extra_materials=((10, rates[1]),),
        )
        assert cost.material is None
        assert cost.total is None

    @pytest.mark.parametrize("weights", [(10, 0), (0, 10)])
    def test_ignores_an_unpriced_idle_slot(self, weights):
        first, second = weights
        cost = projected_cost(
            currency="EUR",
            expenses=None,
            seconds=100,
            grams=first,
            cost_per_kg=15 if first else None,
            extra_materials=((second, 15 if second else None),),
        )
        assert cost.material == 0.15

    @pytest.mark.parametrize(
        ("rate", "expected"),
        [(20.0, (2.0, 5.1, 1.02)), (0.0, (0.0, 2.6, 0.52)), (None, (None, None, None))],
        ids=["priced", "free", "unknown"],
    )
    def test_prices_only_configured_rates(self, rate, expected):
        expenses = PrinterExpenses(
            acquisition_cost=500,
            lifetime_hours=1000,
            lifetime_maintenance=0,
            power_watts=200,
            electricity_per_kwh=0.2,
            extra_per_hour=0.5,
            failure_rate_percent=20,
        )

        cost = projected_cost(
            currency="EUR", expenses=expenses, seconds=7200, grams=100, cost_per_kg=rate
        )

        assert (cost.material, cost.total, cost.failure_allowance) == expected
        assert cost.machine == 2.0
        assert cost.electricity == 0.08
        assert cost.energy_kwh == 0.4

    def test_material_only_is_a_partial_estimate(self):
        cost = projected_cost(
            currency="USD", expenses=None, seconds=60, grams=50, cost_per_kg=12
        )

        assert cost.material == 0.6
        assert cost.electricity is None
        assert cost.machine is None
        assert cost.failure_allowance is None
        assert cost.energy_kwh is None
        assert cost.total is None


class TestPieceCosts:
    def test_spreads_expected_reprints_across_successfully_printed_pieces(self):
        estimate = ProductionEstimate(
            currency="USD",
            pieces=2,
            print_minutes=120,
            materials=[CostedMaterial(name="PLA", grams=200, cost_per_kg=40)],
            printer=CostedPrinter(
                name="Voron",
                expenses=PrinterExpenses(
                    acquisition_cost=1000,
                    lifetime_hours=1000,
                    lifetime_maintenance=0,
                    power_watts=0,
                    electricity_per_kwh=0,
                    extra_per_hour=0,
                    failure_rate_percent=20,
                ),
            ),
            pricing=PricingRates(margin_percent=20, tax_percent=10),
        )

        costs = piece_costs(estimate)

        assert costs.material == 4
        assert costs.amortization == 1
        assert costs.reprints == 1.25
        assert costs.production == 6.25
        assert costs.price_before_tax == 7.8125
        assert costs.profit == 1.5625
        assert costs.tax == 0.7813
        assert costs.final_price == 8.5938

    def test_prorates_full_print_cost(self):
        estimate = ProductionEstimate(
            currency="EUR",
            pieces=2,
            print_minutes=120,
            materials=[
                CostedMaterial(name="PLA", grams=100, cost_per_kg=20),
                CostedMaterial(name="PETG", grams=50, cost_per_kg=30),
            ],
            printer=CostedPrinter(
                name="Voron",
                expenses=PrinterExpenses(
                    acquisition_cost=500,
                    lifetime_hours=1000,
                    lifetime_maintenance=100,
                    power_watts=200,
                    electricity_per_kwh=0.25,
                    extra_per_hour=1,
                ),
            ),
            pricing=PricingRates(margin_percent=20, tax_percent=10),
        )

        costs = piece_costs(estimate)

        assert costs.model_dump() == {
            "material": 1.75,
            "amortization": 0.5,
            "maintenance": 0.1,
            "electricity": 0.05,
            "extra": 1.0,
            "reprints": 0,
            "production": 3.4,
            "price_before_tax": 4.25,
            "profit": 0.85,
            "tax": 0.425,
            "final_price": 4.675,
        }

    @pytest.mark.parametrize("grams,expected", [(0, 0), (0.05, 0.0001)])
    def test_prices_material_only_at_four_decimal_precision(self, grams, expected):
        estimate = ProductionEstimate(
            currency="USD",
            pieces=1,
            print_minutes=0,
            materials=[CostedMaterial(name="PLA", grams=grams, cost_per_kg=1)],
            printer=None,
            pricing=PricingRates(margin_percent=0, tax_percent=0),
        )

        assert piece_costs(estimate).final_price == expected


class TestStoppedRunCost:
    def test_omits_cost_without_elapsed_time_or_material_evidence(self):
        job = print_job_config(
            file_id=1,
            model_id=1,
            remote_filename="hook.gcode",
            state=PrintJobState.CANCELLED,
            production_rates={
                "currency": "EUR",
                "machine_per_hour": 2,
                "material_per_kg": 20,
                "slicer_seconds": 7200,
                "slicer_grams": 200,
            },
        )

        finish_job_cost(job)

        assert job.production_cost is None

    def test_estimates_only_the_observed_fraction_of_material(self):
        start = utcnow()
        job = print_job_config(
            file_id=1,
            model_id=1,
            remote_filename="hook.gcode",
            state=PrintJobState.FAILED,
            started_at=start,
            finished_at=start + timedelta(minutes=30),
            progress=0.25,
            production_rates={
                "currency": "EUR",
                "machine_per_hour": 2,
                "material_per_kg": 20,
                "slicer_seconds": 7200,
                "slicer_grams": 200,
            },
        )
        finish_job_cost(job)
        assert job.production_cost == {
            "currency": "EUR",
            "material": 1,
            "machine": 1,
            "total": 2,
            "estimated": True,
        }

    def test_omits_the_material_cost_when_stop_usage_is_unknown(self):
        job = print_job_config(
            file_id=1,
            model_id=1,
            remote_filename="hook.gcode",
            state=PrintJobState.CANCELLED,
            actual_duration_s=900,
            production_rates={
                "currency": "EUR",
                "machine_per_hour": 2,
                "material_per_kg": 20,
                "slicer_seconds": 7200,
                "slicer_grams": 200,
            },
        )
        finish_job_cost(job)
        assert job.production_cost == {
            "currency": "EUR",
            "material": None,
            "machine": 0.5,
            "total": 0.5,
            "estimated": False,
        }


class TestFinishedRunCost:
    """A finished run is charged for the best evidence of its length."""

    START = utcnow()

    def _finish(self, **evidence):
        job = print_job_config(
            file_id=1,
            model_id=1,
            remote_filename="hook.gcode",
            filament_used_g=50,
            **{
                "state": PrintJobState.COMPLETED,
                "started_at": self.START,
                "finished_at": self.START + timedelta(minutes=30),
                "production_rates": {
                    "currency": "EUR",
                    "machine_per_hour": 2,
                    "material_per_kg": 20,
                    "slicer_seconds": 7200,
                    "slicer_grams": 200,
                },
                **evidence,
            },
        )
        rates = dict(job.production_rates)
        finish_job_cost(job)
        assert job.production_rates == rates
        return job

    @pytest.mark.parametrize(
        ("evidence", "machine", "estimated"),
        [
            pytest.param({}, 1, True, id="observed"),
            pytest.param({"actual_duration_s": 900}, 0.5, False, id="measured"),
            pytest.param({"actual_duration_s": 0}, 0, False, id="measured-zero"),
            pytest.param(
                {"finished_at": START + timedelta(milliseconds=400)},
                0,
                True,
                id="under-a-second",
            ),
            pytest.param({"started_at": None}, 4, True, id="no-start"),
            pytest.param({"finished_at": START}, 4, True, id="instant"),
            pytest.param(
                {"finished_at": START - timedelta(minutes=5)}, 4, True, id="reversed"
            ),
            pytest.param(
                {"state": PrintJobState.FAILED, "finished_at": START},
                0,
                True,
                id="failed-at-once",
            ),
        ],
    )
    def test_prefers_evidence_to_the_slicer(self, evidence, machine, estimated):
        job = self._finish(**evidence)

        assert job.production_cost["machine"] == machine
        assert job.production_cost["estimated"] is estimated

    def test_never_records_an_observed_time_as_measured(self):
        assert self._finish().actual_duration_s is None

    def test_leaves_out_the_time_a_finished_run_stood_still(self):
        rates = {
            "currency": "EUR",
            "machine_per_hour": 2,
            "material_per_kg": 20,
            "slicer_seconds": 7200,
            "slicer_grams": 200,
            "stopped_seconds": 900,
        }

        job = self._finish(production_rates=rates)

        assert job.production_cost["machine"] == 0.5
        assert job.production_cost["estimated"] is True
