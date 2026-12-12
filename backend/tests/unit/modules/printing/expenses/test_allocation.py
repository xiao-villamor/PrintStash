"""Every unit keeps its original exact share through partial deliveries."""

from decimal import Decimal

import pytest

from app.modules.printing.expenses.allocation import (
    PositionRange,
    allocate_money,
    credit_allocation,
    return_positions,
    select_positions,
)
from app.modules.printing.expenses.calculation import calculate_lot, calculate_shipment
from app.modules.printing.expenses.money import Currency, Money
from app.schemas.expenses import ShipmentDraft

EUR = Currency("EUR", 2)


class TestAllocation:
    def test_mixed_shipment_matches_reference(
        self,
    ):
        draft = ShipmentDraft.model_validate(
            {
                "currency": "EUR",
                "items": [{"lot_id": 18, "quantity": 1}, {"lot_id": 12, "quantity": 2}],
                "lines": [
                    {
                        "kind": "fixed",
                        "label": "Caja",
                        "category": "packaging",
                        "amount": "1",
                    },
                    {
                        "kind": "fixed",
                        "label": "Porte",
                        "category": "shipping",
                        "amount": "4.01",
                    },
                ],
            }
        )
        lot_a = calculate_lot("EUR", 2, [Money("EUR", 4_000_000)]).allocate(12, EUR)
        lot_b = calculate_lot("EUR", 1, [Money("EUR", 3_000_000)]).allocate(18, EUR)
        positions = [PositionRange(18, 1, 2), PositionRange(12, 1, 3)]
        shipment = calculate_shipment(EUR, positions, [lot_b, lot_a], draft.lines)
        assert shipment.total_minor_units == 1201
        assert [line.allocation.total_minor_units for line in shipment.lines] == [
            100,
            401,
        ]
        assert [
            shipment.total_for([PositionRange(lot_id, ordinal, ordinal + 1)])
            for lot_id, ordinal in [(12, 1), (12, 2), (18, 1)]
        ] == [368, 367, 466]

    def test_partial_shipments_preserve_lot_shares(
        self,
    ):
        lot = calculate_lot("EUR", 3, [Money("EUR", 10_000_000)]).allocate(7, EUR)
        first = select_positions(7, 3, [], 2)
        second = select_positions(7, 3, first, 1)
        assert first == (PositionRange(7, 1, 3),)
        assert second == (PositionRange(7, 3, 4),)
        assert calculate_shipment(EUR, first, [lot], []).total_minor_units == 667
        assert calculate_shipment(EUR, second, [lot], []).total_minor_units == 333

    @pytest.mark.parametrize(("code", "exponent"), [("EUR", 2), ("JPY", 0), ("KWD", 3)])
    def test_allocation_conserves_minor_units(self, code, exponent):
        currency = Currency(code, exponent)
        for count in range(1, 13):
            for minor_units in range(-19, 20):
                positions = [PositionRange(4, 1, count + 1)]
                amount = Money(code, minor_units * 10 ** (6 - exponent))
                allocation = allocate_money(amount, currency, positions)
                shares = [
                    span.minor_units_per_position
                    for span in allocation.spans
                    for _ in range(span.positions.quantity)
                ]
                assert sum(shares) == minor_units
                assert len(shares) == count
                assert max(shares) - min(shares) <= 1
                assert list(map(abs, shares)) == sorted(map(abs, shares), reverse=True)

    def test_minor_rounding_is_half_up_per_line(
        self,
    ):
        amount = Money.from_decimal("EUR", Decimal("-0.005"))
        allocation = allocate_money(amount, EUR, [PositionRange(1, 1, 2)])
        assert allocation.total_minor_units == -1
        assert EUR.rounding_adjustment_micros(amount) == -5000

    def test_large_ranges_stay_compact(
        self,
    ):
        end = 1_000_000_001
        positions = [PositionRange(1, 1, end)]
        allocation = allocate_money(Money("EUR", 30_000), EUR, positions)
        assert [
            (span.positions, span.minor_units_per_position) for span in allocation.spans
        ] == [(PositionRange(1, 1, 4), 1), (PositionRange(1, 4, end), 0)]
        assert select_positions(1, end - 1, [PositionRange(1, 2, end - 1)], 2) == (
            PositionRange(1, 1, 2),
            PositionRange(1, end - 1, end),
        )

    def test_position_selection_rejects_invalid_ranges(
        self,
    ):
        with pytest.raises(ValueError):
            PositionRange(1, 0, 1)
        with pytest.raises(ValueError, match="overlap"):
            select_positions(1, 4, [PositionRange(1, 1, 3), PositionRange(1, 2, 4)], 1)
        with pytest.raises(ValueError, match="available"):
            select_positions(1, 4, [PositionRange(1, 1, 4)], 2)

    def test_return_restocks_only_reusable_positions(
        self,
    ):
        shipped = [PositionRange(1, 1, 4)]
        result = return_positions(
            shipped, [PositionRange(1, 2, 4)], [PositionRange(1, 3, 4)]
        )
        assert result.returned == (PositionRange(1, 2, 4),)
        assert result.restocked == (PositionRange(1, 3, 4),)

    @pytest.mark.parametrize(("returned", "restocked"), [(3, 3), (2, 1)])
    def test_return_rejects_positions_outside_source(self, returned, restocked):
        with pytest.raises(ValueError, match="outside"):
            return_positions(
                [PositionRange(1, 1, 3)],
                [PositionRange(1, returned, returned + 1)],
                [PositionRange(1, restocked, restocked + 1)],
            )

    def test_credit_reverses_selected_original_shares(
        self,
    ):
        positions = [PositionRange(1, 2, 4)]
        original = allocate_money(
            Money("EUR", 10_000_000), EUR, [PositionRange(1, 1, 4)]
        )
        partial = credit_allocation(original, positions, amount_minor_units=334)
        rest = credit_allocation(original, positions, previous_credits=[partial])
        assert partial.total_minor_units == -334
        assert rest.total_minor_units == -332
        assert original.total_minor_units == 1000
        assert partial.spans[0].minor_units_per_position == -333
        assert rest.spans[0].positions == PositionRange(1, 3, 4)

    def test_credit_rejects_request_above_selected_balance(
        self,
    ):
        positions = [PositionRange(1, 2, 4)]
        original = allocate_money(
            Money("EUR", 10_000_000), EUR, [PositionRange(1, 1, 4)]
        )
        credit = credit_allocation(original, positions, amount_minor_units=334)
        with pytest.raises(ValueError, match="balance"):
            credit_allocation(
                original, positions, previous_credits=[credit], amount_minor_units=333
            )
        assert original.total_minor_units == 1000
        assert credit.total_minor_units == -334

    def test_shipment_rejects_currency_mismatch(
        self,
    ):
        positions = [PositionRange(1, 1, 2)]
        yen = Currency("JPY", 0)
        source = allocate_money(Money("JPY", 1_000_000), yen, positions)
        with pytest.raises(ValueError, match="currency"):
            calculate_shipment(EUR, positions, [source], [])

    def test_credit_detects_overdrawn_position_outside_new_selection(
        self,
    ):
        original = allocate_money(Money("EUR", 30_000), EUR, [PositionRange(1, 1, 4)])
        first = credit_allocation(original, [PositionRange(1, 1, 2)])
        with pytest.raises(ValueError, match="original position balance"):
            credit_allocation(
                original, [PositionRange(1, 3, 4)], previous_credits=[first, first]
            )

    def test_credit_preserves_gaps_between_ranges(
        self,
    ):
        positions = [
            PositionRange(1, 1, 3),
            PositionRange(1, 5, 6),
            PositionRange(2, 1, 3),
        ]
        original = allocate_money(Money("EUR", 120_000), EUR, positions)
        partial = credit_allocation(original, positions, amount_minor_units=7)
        assert [span.positions for span in partial.spans] == positions[:2]
        rest = credit_allocation(original, positions, previous_credits=[partial])
        assert [span.positions for span in rest.spans] == positions[1:]
        assert rest.total_minor_units == -5

    def test_shipment_rejects_uncovered_positions(
        self,
    ):
        original = allocate_money(Money("EUR", 10_000), EUR, [PositionRange(1, 1, 2)])
        with pytest.raises(ValueError, match="outside"):
            calculate_shipment(EUR, [PositionRange(1, 1, 3)], [original], [])
