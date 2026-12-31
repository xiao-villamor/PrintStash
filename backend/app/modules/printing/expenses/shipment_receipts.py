"""Build reviewed shipment costs and credits from frozen ordinal shares."""

import hashlib
import json
from collections import defaultdict
from collections.abc import Sequence

from pydantic import BaseModel

from app.core.errors import ErrorKind, OperationError
from app.db.models.cost_lots import CostLot
from app.modules.printing.expenses.allocation import (
    ALLOCATION_VERSION,
    Allocation,
    AllocationSpan,
    PositionRange,
    ReturnedPositions,
    allocate_lot,
    credit_allocation,
)
from app.modules.printing.expenses.calculation import (
    CALCULATION_VERSION,
    calculate_shipment,
)
from app.modules.printing.expenses.money import Currency, Money
from app.schemas.expenses import ShipmentDraft
from app.schemas.shipments import (
    CreditEffect,
    MonetaryCorrection,
    PostedAllocation,
    PostedCredit,
    ReturnEffect,
    ShipmentAllocation,
    ShipmentExpense,
    ShipmentLot,
    ShipmentRange,
    ShipmentShare,
)


def digest(payload: BaseModel, *, exclude_unset: bool = False) -> str:
    return digest_payload(payload.model_dump(mode="json", exclude_unset=exclude_unset))


def digest_payload(payload: dict) -> str:
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def ranges(positions: Sequence[PositionRange]) -> tuple[ShipmentRange, ...]:
    return tuple(
        ShipmentRange(lot_id=p.lot_id, start=p.start, end=p.end) for p in positions
    )


def positions(ranges: Sequence[ShipmentRange]) -> tuple[PositionRange, ...]:
    return tuple(PositionRange(p.lot_id, p.start, p.end) for p in ranges)


def _posted(allocation: Allocation) -> PostedAllocation:
    return PostedAllocation(
        positions=tuple(
            ShipmentShare(
                lot_id=span.positions.lot_id,
                start=span.positions.start,
                end=span.positions.end,
                minor_units_per_position=span.minor_units_per_position,
            )
            for span in allocation.spans
        ),
        minor_units=allocation.total_minor_units,
        method=allocation.method,
    )


def _allocation(row: PostedAllocation, currency: Currency, version: int) -> Allocation:
    return Allocation(
        currency,
        tuple(
            AllocationSpan(
                PositionRange(p.lot_id, p.start, p.end), p.minor_units_per_position
            )
            for p in row.positions
        ),
        row.method,
        version,
    )


def calculate(
    draft: ShipmentDraft,
    currency: Currency,
    lots: dict[int, CostLot],
    selected: Sequence[PositionRange],
) -> ShipmentAllocation:
    sources = []
    allocations = []
    try:
        for lot in lots.values():
            assert lot.id is not None and lot.total_micros is not None
            sources.append(
                ShipmentLot(
                    lot_id=lot.id,
                    reference=lot.reference,
                    version=lot.version,
                    accepted_units=lot.accepted_units,
                    total=lot.total_micros,
                )
            )
            allocations.append(
                allocate_lot(
                    Money(lot.currency, lot.total_micros),
                    currency,
                    lot.id,
                    lot.accepted_units,
                )
            )
        result = calculate_shipment(currency, selected, allocations, draft.lines)
    except ValueError as error:
        raise OperationError(
            "shipment_invalid_cost", kind=ErrorKind.UNPROCESSABLE
        ) from error
    return ShipmentAllocation(
        currency=draft.currency,
        currency_exponent=currency.exponent,
        calculation_version=CALCULATION_VERSION,
        allocation_version=ALLOCATION_VERSION,
        lots=tuple(sources),
        positions=ranges(selected),
        manufacturing=_posted(result.manufacturing),
        lines=tuple(
            ShipmentExpense(
                line_id=line_id,
                line=line.expense.line,
                amount=line.expense.amount.micros,
                rounding_adjustment=line.rounding_adjustment_micros,
                allocation=_posted(line.allocation),
            )
            for line_id, line in enumerate(result.lines, start=1)
        ),
        total_minor_units=result.total_minor_units,
    )


def returned_effect(selection: ReturnedPositions) -> ReturnEffect:
    return ReturnEffect(
        returned=ranges(selection.returned), restocked=ranges(selection.restocked)
    )


def calculate_credits(
    original: ShipmentAllocation,
    payload: MonetaryCorrection,
    history: Sequence[CreditEffect],
) -> CreditEffect:
    currency = Currency(original.currency, original.currency_exponent)
    version = original.allocation_version
    issued = {line.line_id: line.allocation for line in original.lines}
    issued[0] = original.manufacturing
    earlier: dict[int, list[Allocation]] = defaultdict(list)
    for correction in history:
        for credit in correction.credits:
            earlier[credit.line_id].append(
                _allocation(credit.allocation, currency, version)
            )

    credits = []
    for credit in payload.credits:
        source = issued.get(credit.line_id)
        if source is None:
            raise OperationError("shipment_line_not_found", kind=ErrorKind.NOT_FOUND)
        amount = None
        if credit.amount is not None:
            amount, remainder = divmod(
                Money.from_decimal(currency.code, credit.amount).micros,
                currency.micros_per_minor_unit,
            )
            if remainder:
                raise OperationError(
                    "shipment_credit_precision", kind=ErrorKind.UNPROCESSABLE
                )
        try:
            applied = credit_allocation(
                _allocation(source, currency, version),
                positions(credit.positions),
                previous_credits=earlier[credit.line_id],
                amount_minor_units=amount,
            )
        except ValueError as error:
            raise OperationError(
                "shipment_invalid_credit", kind=ErrorKind.CONFLICT
            ) from error
        if not applied.spans:
            raise OperationError("shipment_credit_exhausted", kind=ErrorKind.CONFLICT)
        earlier[credit.line_id].append(applied)
        credits.append(
            PostedCredit(line_id=credit.line_id, allocation=_posted(applied))
        )
    return CreditEffect(credits=tuple(credits))
