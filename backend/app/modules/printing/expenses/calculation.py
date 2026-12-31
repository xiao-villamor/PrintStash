"""Compose scoped expense lines, manufacturing costs, and quoted prices."""

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import assert_never

from app.db.models.expense_catalog import ExpenseCategory, ExpenseScope
from app.modules.printing.expenses.allocation import (
    Allocation,
    PositionRange,
    allocate_lot,
    allocate_money,
    normalize_positions,
)
from app.modules.printing.expenses.money import (
    INT64_MAX,
    MICROS_PER_UNIT,
    Currency,
    Money,
    checked_int64,
    round_half_up,
)
from app.schemas.expenses import (
    BudgetPricing,
    DurationExpense,
    ExpenseLine,
    FixedExpense,
    PercentageExpense,
    UnitExpense,
)

CALCULATION_VERSION = 1


@dataclass(frozen=True, slots=True)
class CalculatedExpense:
    line: ExpenseLine
    amount: Money


@dataclass(frozen=True, slots=True)
class ExpenseComposition:
    scope: ExpenseScope
    lines: tuple[CalculatedExpense, ...]
    amount: Money


def _piece_count(pieces: int) -> int:
    if not 0 <= checked_int64(pieces) < INT64_MAX:
        raise ValueError("Piece count must leave room for the exclusive end ordinal")
    return pieces


def _unrounded_amount(line: ExpenseLine) -> Fraction:
    # Decimal inputs are finite. A rational intermediate keeps even divisions
    # by 60 exact up to the single half-up consolidation.
    match line:
        case FixedExpense():
            return Fraction(line.amount)
        case UnitExpense():
            return Fraction(line.quantity) * Fraction(line.unit_price)
        case DurationExpense():
            return Fraction(line.minutes) * Fraction(line.hourly_rate) / 60
        case PercentageExpense():
            return Fraction(line.base_amount) * Fraction(line.rate)
        case _:
            assert_never(line)


def compose_expenses(
    currency: str,
    scope: ExpenseScope,
    lines: Sequence[ExpenseLine],
    *,
    accepted_units: int | None = None,
) -> ExpenseComposition:
    if scope == ExpenseScope.PIECE:
        if accepted_units is None:
            raise ValueError("Piece expenses require the accepted unit count")
        multiplier = _piece_count(accepted_units)
    else:
        if accepted_units is not None:
            raise ValueError("Only piece expenses take an accepted unit count")
        multiplier = 1

    calculated: list[CalculatedExpense] = []
    for line in lines:
        if (
            line.category == ExpenseCategory.COMMISSION
            or isinstance(line, PercentageExpense)
        ) and scope not in (ExpenseScope.LOT, ExpenseScope.SHIPMENT):
            raise ValueError("Sale-based expenses require a lot or shipment scope")
        amount = Money(
            currency,
            round_half_up(_unrounded_amount(line) * multiplier * MICROS_PER_UNIT),
        )
        calculated.append(CalculatedExpense(line, amount))
    return ExpenseComposition(
        scope,
        tuple(calculated),
        Money(currency, sum(line.amount.micros for line in calculated)),
    )


@dataclass(frozen=True, slots=True)
class BudgetCost:
    pieces: int
    pricing: BudgetPricing
    attempt_expenses: ExpenseComposition
    lot_expenses: ExpenseComposition
    piece_expenses: ExpenseComposition
    shipment_expenses: ExpenseComposition
    repeatable: Money
    failure_provision: Money
    base_cost: Money
    cost_per_piece: Money
    price_before_tax: Money
    commission: Money
    margin: Money
    tax: Money
    final_price: Money


def calculate_budget(
    production_cost: Money,
    pieces: int,
    pricing: BudgetPricing,
    *,
    attempt_lines: Sequence[ExpenseLine] = (),
    lot_lines: Sequence[ExpenseLine] = (),
    piece_lines: Sequence[ExpenseLine] = (),
    shipment_lines: Sequence[ExpenseLine] = (),
) -> BudgetCost:
    """Quote one batch starting from its repeatable cost before expense lines."""
    if not _piece_count(pieces):
        raise ValueError("Budget requires at least one piece")
    if production_cost.micros < 0:
        raise ValueError("Repeatable production cost must be nonnegative")
    if any(
        isinstance(line, PercentageExpense) for line in (*lot_lines, *shipment_lines)
    ):
        raise ValueError(
            "Budget percentages use the pricing rates; use a fixed amount for other bases"
        )

    currency = production_cost.currency
    attempts = compose_expenses(currency, ExpenseScope.ATTEMPT, attempt_lines)
    lot = compose_expenses(currency, ExpenseScope.LOT, lot_lines)
    piece = compose_expenses(
        currency, ExpenseScope.PIECE, piece_lines, accepted_units=pieces
    )
    shipment = compose_expenses(currency, ExpenseScope.SHIPMENT, shipment_lines)

    repeatable = Money(currency, production_cost.micros + attempts.amount.micros)
    fail = Fraction(pricing.failure_rate)
    margin_rate = Fraction(pricing.margin_rate)
    commission_rate = Fraction(pricing.commission_rate)

    provision = repeatable.micros * fail / (1 - fail)
    base = (
        repeatable.micros
        + provision
        + lot.amount.micros
        + piece.amount.micros
        + shipment.amount.micros
    )
    price = base / (1 - margin_rate - commission_rate)
    tax = price * Fraction(pricing.tax_rate)
    return BudgetCost(
        pieces=pieces,
        pricing=pricing,
        attempt_expenses=attempts,
        lot_expenses=lot,
        piece_expenses=piece,
        shipment_expenses=shipment,
        repeatable=repeatable,
        failure_provision=Money(currency, round_half_up(provision)),
        base_cost=Money(currency, round_half_up(base)),
        cost_per_piece=Money(currency, round_half_up(base / pieces)),
        price_before_tax=Money(currency, round_half_up(price)),
        commission=Money(currency, round_half_up(price * commission_rate)),
        margin=Money(currency, round_half_up(price * margin_rate)),
        tax=Money(currency, round_half_up(tax)),
        final_price=Money(currency, round_half_up(price + tax)),
    )


@dataclass(frozen=True, slots=True)
class LotCost:
    accepted_units: int
    lot_expenses: ExpenseComposition
    piece_expenses: ExpenseComposition
    total: Money
    cost_per_piece: Money | None

    def allocate(self, lot_id: int, currency: Currency) -> Allocation:
        return allocate_lot(self.total, currency, lot_id, self.accepted_units)


def calculate_lot(
    currency: str,
    accepted_units: int,
    attempt_costs: Sequence[Money],
    *,
    lot_lines: Sequence[ExpenseLine] = (),
    piece_lines: Sequence[ExpenseLine] = (),
) -> LotCost:
    """Compose the costs of actual attempts, including their applied expenses."""
    _piece_count(accepted_units)
    for cost in attempt_costs:
        cost.require_currency(currency)
        if cost.micros < 0:
            raise ValueError("Attempt cost must be nonnegative")
    lot = compose_expenses(currency, ExpenseScope.LOT, lot_lines)
    piece = compose_expenses(
        currency, ExpenseScope.PIECE, piece_lines, accepted_units=accepted_units
    )
    total = Money(
        currency,
        sum(cost.micros for cost in attempt_costs)
        + lot.amount.micros
        + piece.amount.micros,
    )
    return LotCost(accepted_units, lot, piece, total, piece_cost(total, accepted_units))


def piece_cost(total: Money, accepted_units: int) -> Money | None:
    """The lot total spread over its accepted pieces; a loss lot has none."""
    if accepted_units == 0:
        return None
    return Money(total.currency, round_half_up(Fraction(total.micros, accepted_units)))


@dataclass(frozen=True, slots=True)
class AllocatedExpense:
    expense: CalculatedExpense
    allocation: Allocation

    @property
    def rounding_adjustment_micros(self) -> int:
        return self.allocation.currency.rounding_adjustment_micros(self.expense.amount)


@dataclass(frozen=True, slots=True)
class ShipmentCost:
    manufacturing: Allocation
    lines: tuple[AllocatedExpense, ...]
    total_minor_units: int

    def total_for(self, positions: Sequence[PositionRange]) -> int:
        return self.manufacturing.for_positions(positions).total_minor_units + sum(
            line.allocation.for_positions(positions).total_minor_units
            for line in self.lines
        )


def calculate_shipment(
    currency: Currency,
    positions: Sequence[PositionRange],
    lot_allocations: Sequence[Allocation],
    lines: Sequence[ExpenseLine],
) -> ShipmentCost:
    """Read frozen manufacturing shares and allocate each shipment expense once."""
    selected = normalize_positions(positions)
    if not selected:
        raise ValueError("Shipment requires at least one position")
    for allocation in lot_allocations:
        if allocation.currency != currency:
            raise ValueError(
                "Lot allocation currency or exponent differs from shipment currency"
            )
        if any(span.minor_units_per_position < 0 for span in allocation.spans):
            raise ValueError("Shipment requires nonnegative manufacturing shares")

    # Project each lot before combining, so unused stock does not contribute to
    # the shipment total or its overflow bound.
    by_lot: dict[int, list[PositionRange]] = {}
    for position in selected:
        by_lot.setdefault(position.lot_id, []).append(position)
    manufacturing_spans = []
    for allocation in lot_allocations:
        source_ids = {position.lot_id for position in allocation.positions}
        included = [
            position for lot_id in source_ids for position in by_lot.get(lot_id, ())
        ]
        manufacturing_spans.extend(allocation.for_positions(included).spans)
    manufacturing = Allocation(currency, tuple(manufacturing_spans)).for_positions(
        selected
    )
    expenses = compose_expenses(currency.code, ExpenseScope.SHIPMENT, lines)
    allocated = tuple(
        AllocatedExpense(expense, allocate_money(expense.amount, currency, selected))
        for expense in expenses.lines
    )
    total = checked_int64(
        manufacturing.total_minor_units
        + sum(line.allocation.total_minor_units for line in allocated)
    )
    return ShipmentCost(manufacturing, allocated, total)
