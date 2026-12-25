"""Additional expenses are valued once in the selected scope."""

from decimal import Decimal, localcontext

import pytest
from pydantic import TypeAdapter, ValidationError

from app.db.models.expense_catalog import ExpenseScope
from app.modules.printing.expenses.allocation import (
    Allocation,
    AllocationSpan,
    PositionRange,
)
from app.modules.printing.expenses.calculation import (
    calculate_budget,
    calculate_lot,
    calculate_shipment,
    compose_expenses,
)
from app.modules.printing.expenses.money import Currency, Money
from app.schemas.expenses import BudgetPricing, ExpenseLine, ShipmentDraft

LINE = TypeAdapter(ExpenseLine)


def fixed(amount: str, *, category: str = "custom") -> ExpenseLine:
    return LINE.validate_python(
        {"kind": "fixed", "category": category, "label": "Expense", "amount": amount}
    )


class TestCalculation:
    def test_shipment_draft_parses_plan_json(
        self,
    ):
        draft = ShipmentDraft.model_validate_json("""
            {"currency":"EUR","reference":"Salida-42",
             "items":[{"lot_id":12,"quantity":2},{"lot_id":18,"quantity":1}],
             "lines":[{"kind":"fixed","category":"packaging","label":"Caja","amount":"1.00"},
                      {"kind":"fixed","category":"shipping","label":"Porte","amount":"4.01"}]}
            """)
        assert [item.lot_id for item in draft.items] == [12, 18]
        assert draft.model_dump(mode="json")["lines"] == [
            {
                "kind": "fixed",
                "category": "packaging",
                "label": "Caja",
                "amount": "1.00",
            },
            {
                "kind": "fixed",
                "category": "shipping",
                "label": "Porte",
                "amount": "4.01",
            },
        ]
        assert LINE.json_schema()["discriminator"]["propertyName"] == "kind"

    @pytest.mark.parametrize(
        "fields",
        [
            {"kind": "bogus", "amount": "1"},
            {"kind": "fixed", "amount": -1},
            {"kind": "fixed", "amount": "NaN"},
            {"kind": "fixed", "amount": "1e-6"},
            {"kind": "fixed", "amount": "0.0000001"},
            {"kind": "fixed", "amount": "1", "quantity": "3"},
            {
                "kind": "unit",
                "quantity": "0",
                "unit": "g",
                "indivisible": False,
                "unit_price": "1",
            },
            {
                "kind": "unit",
                "quantity": "1.5",
                "unit": "piece",
                "indivisible": True,
                "unit_price": "1",
            },
            {"kind": "duration", "minutes": "0", "hourly_rate": "1"},
            {"kind": "percentage", "rate": "1.000001", "base_amount": "3"},
        ],
    )
    def test_line_rejects_invalid_variant_fields(self, fields):
        with pytest.raises(ValidationError):
            LINE.validate_python({"label": "Line", "category": "commission", **fields})

    @pytest.mark.parametrize(
        ("fields", "expected"),
        [
            ({"kind": "fixed", "amount": "0"}, 0),
            (
                {
                    "kind": "unit",
                    "quantity": "0.500000",
                    "unit": "g",
                    "indivisible": False,
                    "unit_price": "0.000001",
                },
                1,
            ),
            ({"kind": "duration", "minutes": "30", "hourly_rate": "2.50"}, 1_250_000),
            ({"kind": "duration", "minutes": "1", "hourly_rate": "0.000090"}, 2),
            ({"kind": "percentage", "rate": "0.05", "base_amount": "20"}, 1_000_000),
        ],
    )
    def test_line_consolidates_exact_amount(self, fields, expected):
        line = LINE.validate_python(
            {"label": "Line", "category": "commission", **fields}
        )
        with localcontext() as context:
            context.prec = 2
            total = compose_expenses("EUR", ExpenseScope.LOT, [line])
        assert total.amount == Money("EUR", expected)

    def test_applied_line_survives_template_revision(
        self,
    ):
        original = {
            "kind": "fixed",
            "category": "packaging",
            "label": "Box",
            "amount": "1.00",
        }
        applied = LINE.validate_python(original)
        first = compose_expenses("EUR", ExpenseScope.SHIPMENT, [applied])
        original["amount"] = "2.00"
        revised = LINE.validate_python(original)
        assert (
            compose_expenses("EUR", ExpenseScope.SHIPMENT, [revised]).amount.micros
            == 2_000_000
        )
        assert first.lines[0].line.model_dump()["amount"] == Decimal("1.00")
        assert compose_expenses("EUR", ExpenseScope.SHIPMENT, [applied]) == first

    def test_technical_limit(
        self,
    ):
        max_amount = Money.from_decimal("EUR", Decimal("9223372036854.775807"))
        assert max_amount.micros == 2**63 - 1
        assert max_amount.decimal == Decimal("9223372036854.775807")
        with pytest.raises(ValueError, match="64-bit"):
            Money.from_decimal("EUR", Decimal("9223372036854.775808"))

    def test_budget_charges_failures_on_repeatable_costs(
        self,
    ):
        pricing = BudgetPricing(
            failure_rate=Decimal("0.25"),
            margin_rate=Decimal("0.15"),
            commission_rate=Decimal("0.05"),
            tax_rate=Decimal("0.20"),
        )
        budget = calculate_budget(
            Money("EUR", 5_000_000),
            4,
            pricing,
            attempt_lines=[fixed("1")],
            lot_lines=[fixed("2"), fixed("1", category="commission")],
            piece_lines=[fixed("0.25")],
            shipment_lines=[fixed("4")],
        )
        assert budget.repeatable.micros == 6_000_000
        assert budget.failure_provision.micros == 2_000_000
        assert budget.base_cost.micros == 16_000_000
        assert budget.cost_per_piece.micros == 4_000_000
        assert budget.price_before_tax.micros == 20_000_000
        assert budget.commission.micros == 1_000_000
        assert budget.margin.micros == 3_000_000
        assert budget.tax.micros == 4_000_000
        assert budget.final_price.micros == 24_000_000

    @pytest.mark.parametrize(
        "rates",
        [
            {"margin_rate": "0.95", "commission_rate": "0.05"},
            {"margin_rate": "0.95", "commission_rate": "0.06"},
            {"failure_rate": "1"},
        ],
    )
    def test_budget_rejects_invalid_rates(self, rates):
        with pytest.raises(ValidationError):
            BudgetPricing.model_validate(rates)

    def test_actual_lot_counts_both_attempts(
        self,
    ):
        lot = calculate_lot(
            "EUR",
            4,
            [Money("EUR", 2_000_000), Money("EUR", 6_000_000)],
            piece_lines=[fixed("0.10")],
        )
        assert lot.total.micros == 8_400_000
        assert lot.cost_per_piece == Money("EUR", 2_100_000)

    def test_empty_yield_keeps_loss(
        self,
    ):
        lot = calculate_lot(
            "EUR", 0, [Money("EUR", 7_000_000)], piece_lines=[fixed("1")]
        )
        assert lot.total.micros == 7_000_000
        assert lot.cost_per_piece is None
        assert lot.allocate(1, Currency("EUR", 2)).spans == ()

    def test_scope_rejects_inapplicable_percentage(
        self,
    ):
        line = LINE.validate_python(
            {
                "kind": "percentage",
                "label": "Fee",
                "category": "commission",
                "rate": "0.1",
                "base_amount": "4",
            }
        )
        with pytest.raises(ValueError, match="scope"):
            compose_expenses("EUR", ExpenseScope.ATTEMPT, [line])

    def test_piece_expense_rounds_after_multiplication(
        self,
    ):
        line = LINE.validate_python(
            {
                "kind": "unit",
                "category": "custom",
                "label": "Line",
                "unit": "g",
                "indivisible": False,
                "quantity": "0.499999",
                "unit_price": "0.000001",
            }
        )
        total = compose_expenses("EUR", ExpenseScope.PIECE, [line], accepted_units=3)
        assert total.amount.micros == 1

    def test_line_overflow_is_rejected(
        self,
    ):
        line = LINE.validate_python(
            {
                "kind": "unit",
                "category": "hardware",
                "label": "Line",
                "unit": "bolt",
                "indivisible": True,
                "quantity": "2",
                "unit_price": "9223372036854.775807",
            }
        )
        with pytest.raises(ValueError, match="64-bit"):
            compose_expenses("EUR", ExpenseScope.LOT, [line])

    def test_budget_accepts_rate_sum_just_below_one(
        self,
    ):
        with localcontext() as context:
            context.prec = 2
            pricing = BudgetPricing.model_validate(
                {"margin_rate": "0.999998", "commission_rate": "0.000001"}
            )
            quote = calculate_budget(Money("EUR", 1), 1, pricing)
        assert quote.price_before_tax == Money("EUR", 1_000_000)


_PRICING = BudgetPricing(
    failure_rate=Decimal("0"),
    margin_rate=Decimal("0"),
    commission_rate=Decimal("0"),
    tax_rate=Decimal("0"),
)
_PERCENT = LINE.validate_python(
    {
        "kind": "percentage",
        "category": "commission",
        "label": "Marketplace",
        "rate": "0.1",
        "base_amount": "25",
    }
)


class TestCalculationRefusals:
    def test_values_a_percentage_line_on_its_base(self) -> None:
        composed = compose_expenses("EUR", ExpenseScope.SHIPMENT, [_PERCENT])

        assert composed.amount.micros == 2_500_000

    @pytest.mark.parametrize(
        ("scope", "units", "message"),
        [
            (ExpenseScope.PIECE, None, "accepted unit count"),
            (ExpenseScope.LOT, 2, "Only piece expenses"),
            (ExpenseScope.PIECE, -1, "exclusive end ordinal"),
        ],
        ids=["piece-without-units", "lot-with-units", "negative-units"],
    )
    def test_refuses_a_unit_count_for_the_wrong_scope(
        self, scope: ExpenseScope, units: int | None, message: str
    ) -> None:
        with pytest.raises(ValueError, match=message):
            compose_expenses("EUR", scope, [fixed("1")], accepted_units=units)

    @pytest.mark.parametrize(
        ("production", "pieces", "lot_lines", "message"),
        [
            (Money("EUR", 1), 0, [], "at least one piece"),
            (Money("EUR", -1), 1, [], "nonnegative"),
            (Money("EUR", 1), 1, [_PERCENT], "pricing rates"),
        ],
        ids=["no-pieces", "negative-cost", "percentage-line"],
    )
    def test_refuses_a_budget_it_cannot_quote(
        self, production: Money, pieces: int, lot_lines: list, message: str
    ) -> None:
        with pytest.raises(ValueError, match=message):
            calculate_budget(production, pieces, _PRICING, lot_lines=lot_lines)

    def test_refuses_a_negative_attempt_cost(self) -> None:
        with pytest.raises(ValueError, match="nonnegative"):
            calculate_lot("EUR", 1, [Money("EUR", -1)])


class TestShipmentRefusals:
    EUR = Currency("EUR", 2)

    def test_refuses_an_empty_shipment(self) -> None:
        with pytest.raises(ValueError, match="at least one position"):
            calculate_shipment(self.EUR, [], [], [])

    def test_refuses_a_lot_in_another_currency(self) -> None:
        lot = calculate_lot("USD", 1, [Money("USD", 1_000_000)]).allocate(
            7, Currency("USD", 2)
        )

        with pytest.raises(ValueError, match="currency"):
            calculate_shipment(self.EUR, [PositionRange(7, 1, 2)], [lot], [])

    def test_refuses_a_negative_manufacturing_share(self) -> None:
        lot = Allocation(self.EUR, (AllocationSpan(PositionRange(7, 1, 2), -1),))

        with pytest.raises(ValueError, match="nonnegative"):
            calculate_shipment(self.EUR, [PositionRange(7, 1, 2)], [lot], [])
