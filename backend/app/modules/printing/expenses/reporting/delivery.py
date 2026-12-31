"""Read issued allocations, returns and credits without joining live claims."""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from app.core.time import ensure_utc
from app.schemas.cost_reports import (
    AdjustmentReference,
    DeliveredLot,
    DeliveredTotals,
    ShipmentReport,
)
from app.schemas.shipments import (
    CreditEffect,
    PostedAllocation,
    ReturnEffect,
    ShipmentRead,
)

from .facts import Entry, Position, micro


@dataclass(frozen=True, slots=True)
class Delivery:
    row: ShipmentRead
    effective_at: datetime

    def postings(
        self, *, kind: Literal["delivery", "credit"]
    ) -> Iterator[tuple[Entry | None, Position]]:
        issue = self.row.receipt
        assert issue is not None
        allocation = issue.allocation
        lines = {line.line_id: line for line in allocation.lines}

        if kind == "credit":
            effect = self.row.change.adjustment
            assert isinstance(effect, CreditEffect)
            components = [
                (credit.line_id, credit.allocation) for credit in effect.credits
            ]
        else:
            components = [
                (0, allocation.manufacturing),
                *((line.line_id, line.allocation) for line in allocation.lines),
            ]

        lots = {lot.lot_id: lot.version for lot in allocation.lots}
        for entry_index, (line_id, share) in enumerate(components, 1):
            line = lines.get(line_id)
            category = line.line.category.value if line else "manufacturing"
            # Original fabrication is already in the lot/attempt book. Its
            # allocated value belongs exclusively to the position view.
            entry = None
            entry_line_id = None
            if kind == "credit" or line is not None:
                entry_line_id = entry_index if kind == "credit" else line_id
                entry = Entry(
                    kind="credit" if kind == "credit" else "shipment",
                    owner_id=self.row.id,
                    revision=self.row.version,
                    line_id=entry_line_id,
                    source_line_id=line_id,
                    effective_at=self.effective_at,
                    currency=allocation.currency,
                    category=category,
                    technical_amount=micro(line.amount)
                    if kind == "delivery" and line
                    else None,
                    posted_amount=_posted(share, allocation.currency_exponent),
                    currency_exponent=allocation.currency_exponent,
                    state=self.row.state.value,
                    issued_version=issue.issued_version,
                    calculation_version=allocation.calculation_version,
                )
            for position in share.positions:
                yield (
                    entry,
                    Position(
                        kind=kind,
                        shipment_id=self.row.id,
                        revision=self.row.version,
                        issued_version=issue.issued_version,
                        allocation_version=allocation.allocation_version,
                        effective_at=self.effective_at,
                        currency=allocation.currency,
                        currency_exponent=allocation.currency_exponent,
                        line_id=line_id,
                        entry_line_id=entry_line_id,
                        category=category,
                        lot_id=position.lot_id,
                        lot_version=lots[position.lot_id],
                        start=position.start,
                        end=position.end,
                        minor_units_per_position=position.minor_units_per_position,
                    ),
                )
                entry = None

    def returns(self) -> Iterator[Position]:
        issue = self.row.receipt
        effect = self.row.change.adjustment
        assert issue is not None and isinstance(effect, ReturnEffect)
        allocation = issue.allocation
        lots = {lot.lot_id: lot.version for lot in allocation.lots}
        restocked = defaultdict(list)
        for span in effect.restocked:
            restocked[span.lot_id].append(span)
        for span in effect.returned:
            # Restock ranges can subdivide one returned range. Emit disjoint
            # spans so that a restocked unit still counts as a single return.
            cursor = span.start
            for part in restocked[span.lot_id]:
                start, end = max(cursor, part.start), min(span.end, part.end)
                if start >= end:
                    continue
                if cursor < start:
                    yield self._return_span(
                        span.lot_id, lots[span.lot_id], cursor, start, False
                    )
                yield self._return_span(
                    span.lot_id, lots[span.lot_id], start, end, True
                )
                cursor = end
            if cursor < span.end:
                yield self._return_span(
                    span.lot_id, lots[span.lot_id], cursor, span.end, False
                )

    def _return_span(
        self, lot_id: int, version: int, start: int, end: int, restocked: bool
    ) -> Position:
        issue = self.row.receipt
        assert issue is not None
        return Position(
            kind="return",
            shipment_id=self.row.id,
            revision=self.row.version,
            issued_version=issue.issued_version,
            allocation_version=issue.allocation.allocation_version,
            effective_at=self.effective_at,
            currency=issue.allocation.currency,
            currency_exponent=issue.allocation.currency_exponent,
            line_id=None,
            entry_line_id=None,
            category=None,
            lot_id=lot_id,
            lot_version=version,
            start=start,
            end=end,
            minor_units_per_position=None,
            restocked=restocked,
        )

    def reference(self, positions: list[Position]) -> ShipmentReport:
        issue = self.row.receipt
        assert issue is not None and self.row.dispatched_at is not None
        allocation = issue.allocation
        units: dict[int, int] = defaultdict(int)
        categories: dict[str, Decimal] = defaultdict(Decimal)
        by_lot: dict[int, dict[str, Decimal]] = defaultdict(
            lambda: defaultdict(Decimal)
        )
        for span in allocation.positions:
            units[span.lot_id] += span.quantity
        for position in positions:
            amount = position.posted_amount
            assert position.category is not None and amount is not None
            categories[position.category] += amount
            by_lot[position.lot_id][position.category] += amount
        total = Decimal(
            f"{allocation.total_minor_units}e-{allocation.currency_exponent}"
        )
        if sum(categories.values()) != total:
            raise ValueError("Shipment allocation does not reconcile")
        return ShipmentReport(
            shipment_id=self.row.id,
            dispatch_version=self.row.version,
            allocation_version=allocation.allocation_version,
            issued_version=issue.issued_version,
            dispatched_at=ensure_utc(self.row.dispatched_at),
            totals=DeliveredTotals(
                shipments=1,
                units=Decimal(sum(units.values())),
                posted_cost=total,
                by_category=dict(sorted(categories.items())),
            ),
            lots=[
                DeliveredLot(
                    lot_id=lot.lot_id,
                    receipt_version=lot.version,
                    units=Decimal(units[lot.lot_id]),
                    posted_cost=sum(by_lot[lot.lot_id].values(), Decimal(0)),
                    by_category=dict(sorted(by_lot[lot.lot_id].items())),
                )
                for lot in sorted(allocation.lots, key=lambda source: source.lot_id)
            ],
        )

    def adjustment(self, positions: list[Position]) -> AdjustmentReference:
        effect = self.row.change.adjustment
        assert effect is not None
        return AdjustmentReference(
            shipment_id=self.row.id,
            revision=self.row.version,
            kind=effect.kind,
            effective_at=self.effective_at,
            posted_amount=(
                sum(
                    (position.posted_amount or Decimal(0) for position in positions),
                    Decimal(0),
                )
                if isinstance(effect, CreditEffect)
                else None
            ),
            returned_units=Decimal(
                sum(
                    position.end - position.start
                    for position in positions
                    if position.kind == "return"
                )
            ),
            restocked_units=Decimal(
                sum(
                    position.end - position.start
                    for position in positions
                    if position.restocked
                )
            ),
        )


def _posted(share: PostedAllocation, exponent: int) -> Decimal:
    return Decimal(f"{share.minor_units}e-{exponent}")
