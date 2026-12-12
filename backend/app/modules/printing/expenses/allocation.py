"""Allocate and reverse posted amounts over compact, stable position ranges."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from app.modules.printing.expenses.money import Currency, Money, checked_int64

ALLOCATION_VERSION = 1


class AllocationMethod(StrEnum):
    QUOTIENT_REMAINDER = "quotient_remainder"
    ORIGINAL_BALANCE = "original_balance"


@dataclass(frozen=True, order=True, slots=True)
class PositionRange:
    lot_id: int
    start: int
    end: int

    def __post_init__(self) -> None:
        if checked_int64(self.lot_id) < 1:
            raise ValueError("Lot ID must be positive")
        if not 1 <= checked_int64(self.start) < checked_int64(self.end):
            raise ValueError(
                "Expected a nonempty half-open range with positive ordinals"
            )

    @property
    def quantity(self) -> int:
        return self.end - self.start


def normalize_positions(
    positions: Sequence[PositionRange],
) -> tuple[PositionRange, ...]:
    """Sort by lot ID and ordinal, merging adjacent ranges and refusing duplicates."""
    result: list[PositionRange] = []
    for current in sorted(positions):
        if result and result[-1].lot_id == current.lot_id:
            previous = result[-1]
            if current.start < previous.end:
                raise ValueError("Position ranges overlap")
            if current.start == previous.end:
                result[-1] = PositionRange(current.lot_id, previous.start, current.end)
                continue
        result.append(current)
    return tuple(result)


def _require_subset(
    selected: tuple[PositionRange, ...], available: tuple[PositionRange, ...]
) -> None:
    available_ranges = iter(available)
    source = next(available_ranges, None)
    for position in selected:
        while source and (source.lot_id, source.end) <= (
            position.lot_id,
            position.start,
        ):
            source = next(available_ranges, None)
        if (
            source is None
            or source.lot_id != position.lot_id
            or source.start > position.start
            or source.end < position.end
        ):
            raise ValueError("Selected positions are outside the source positions")


def select_positions(
    lot_id: int, accepted_units: int, occupied: Sequence[PositionRange], quantity: int
) -> tuple[PositionRange, ...]:
    """Take the lowest free positions from a caller-supplied occupancy snapshot."""
    end = _lot_end(lot_id, accepted_units)
    remaining = checked_int64(quantity)
    if remaining <= 0 or remaining > accepted_units:
        raise ValueError(
            "Requested quantity exceeds available positions or is not positive"
        )

    blocked = normalize_positions(occupied)
    _require_subset(blocked, (PositionRange(lot_id, 1, end),))

    selected: list[PositionRange] = []
    start = 1
    for boundary in (*blocked, None):
        stop = boundary.start if boundary else end
        taken = min(stop - start, remaining)
        if taken:
            selected.append(PositionRange(lot_id, start, start + taken))
            remaining -= taken
        if not remaining:
            return tuple(selected)
        if boundary:
            start = boundary.end
    raise ValueError("Requested quantity exceeds available positions")


def _lot_end(lot_id: int, accepted_units: int) -> int:
    if checked_int64(lot_id) < 1 or checked_int64(accepted_units) < 0:
        raise ValueError("Expected a positive lot ID and nonnegative accepted quantity")
    return checked_int64(accepted_units + 1)


@dataclass(frozen=True, slots=True)
class AllocationSpan:
    positions: PositionRange
    minor_units_per_position: int

    def __post_init__(self) -> None:
        checked_int64(self.minor_units_per_position)

    @property
    def total_minor_units(self) -> int:
        return self.positions.quantity * self.minor_units_per_position


@dataclass(frozen=True, slots=True)
class Allocation:
    currency: Currency
    spans: tuple[AllocationSpan, ...]
    method: AllocationMethod = AllocationMethod.QUOTIENT_REMAINDER
    version: int = ALLOCATION_VERSION

    def __post_init__(self) -> None:
        if type(self.version) is not int or self.version != ALLOCATION_VERSION:
            raise ValueError("Unsupported allocation version")
        if not isinstance(self.method, AllocationMethod):
            raise ValueError("Unsupported allocation method")
        compact: list[AllocationSpan] = []
        for span in sorted(self.spans, key=lambda span: span.positions):
            current = span.positions
            if compact and compact[-1].positions.lot_id == current.lot_id:
                previous = compact[-1]
                if current.start < previous.positions.end:
                    raise ValueError("Position ranges overlap")
                if (
                    current.start == previous.positions.end
                    and span.minor_units_per_position
                    == previous.minor_units_per_position
                ):
                    combined = PositionRange(
                        current.lot_id, previous.positions.start, current.end
                    )
                    compact[-1] = AllocationSpan(
                        combined, span.minor_units_per_position
                    )
                    continue
            compact.append(span)
        # Each span can be stored independently, as can the sum of all spans.
        for span in compact:
            checked_int64(span.total_minor_units)
        checked_int64(sum(span.total_minor_units for span in compact))
        object.__setattr__(self, "spans", tuple(compact))

    @property
    def total_minor_units(self) -> int:
        return sum(span.total_minor_units for span in self.spans)

    @property
    def positions(self) -> tuple[PositionRange, ...]:
        return normalize_positions([span.positions for span in self.spans])

    def for_positions(self, positions: Sequence[PositionRange]) -> Allocation:
        """Read the original shares for exactly the selected positions."""
        selected = normalize_positions(positions)
        _require_subset(selected, self.positions)
        result: list[AllocationSpan] = []
        sources = iter(self.spans)
        source = next(sources, None)
        for position in selected:
            while source:
                available = source.positions
                if (available.lot_id, available.start) >= (
                    position.lot_id,
                    position.end,
                ):
                    break
                if (
                    available.lot_id == position.lot_id
                    and available.end > position.start
                ):
                    overlap = PositionRange(
                        position.lot_id,
                        max(position.start, available.start),
                        min(position.end, available.end),
                    )
                    result.append(
                        AllocationSpan(overlap, source.minor_units_per_position)
                    )
                if (available.lot_id, available.end) > (position.lot_id, position.end):
                    break
                source = next(sources, None)
        return Allocation(self.currency, tuple(result), self.method, self.version)


def allocate_money(
    amount: Money, currency: Currency, positions: Sequence[PositionRange]
) -> Allocation:
    ordered = normalize_positions(positions)
    count = checked_int64(sum(position.quantity for position in ordered))
    if not count:
        raise ValueError("Allocation requires at least one position")
    total = currency.minor_units(amount)
    share, remainder = divmod(abs(total), count)
    sign = -1 if total < 0 else 1
    spans: list[AllocationSpan] = []
    for position in ordered:
        extra = min(remainder, position.quantity)
        split = position.start + extra
        if extra:
            spans.append(
                AllocationSpan(
                    PositionRange(position.lot_id, position.start, split),
                    sign * (share + 1),
                )
            )
            remainder -= extra
        if split < position.end:
            spans.append(
                AllocationSpan(
                    PositionRange(position.lot_id, split, position.end), sign * share
                )
            )
    return Allocation(currency, tuple(spans))


def allocate_lot(
    amount: Money, currency: Currency, lot_id: int, accepted_units: int
) -> Allocation:
    end = _lot_end(lot_id, accepted_units)
    amount.require_currency(currency.code)
    if not accepted_units:
        return Allocation(currency, ())
    return allocate_money(amount, currency, [PositionRange(lot_id, 1, end)])


@dataclass(frozen=True, slots=True)
class ReturnedPositions:
    returned: tuple[PositionRange, ...]
    restocked: tuple[PositionRange, ...]


def return_positions(
    shipped: Sequence[PositionRange],
    returned: Sequence[PositionRange],
    restocked: Sequence[PositionRange],
) -> ReturnedPositions:
    """Check a physical return against the positions still eligible for return."""
    selected = normalize_positions(returned)
    reusable = normalize_positions(restocked)
    if not selected:
        raise ValueError("A return requires at least one position")
    _require_subset(selected, normalize_positions(shipped))
    _require_subset(reusable, selected)
    return ReturnedPositions(selected, reusable)


def _remaining_allocation(
    original: Allocation, credits: Sequence[Allocation]
) -> Allocation:
    positions = original.positions
    # Sweep signed changes at range boundaries. Zero-balance spans preserve the
    # positions of the original line so a fully refunded unit is still known.
    changes: dict[tuple[int, int], int] = defaultdict(int)
    for index, allocation in enumerate((original, *credits)):
        if allocation.currency != original.currency:
            raise ValueError("Credit currency differs from original currency")
        _require_subset(allocation.positions, positions)
        is_original = index == 0
        for span in allocation.spans:
            amount = span.minor_units_per_position
            if (is_original and amount < 0) or (not is_original and amount > 0):
                raise ValueError(
                    "Expected original charges followed by negative credits"
                )
            position = span.positions
            changes[position.lot_id, position.start] += amount
            changes[position.lot_id, position.end] -= amount

    boundaries = iter(sorted(changes))
    spans: list[AllocationSpan] = []
    boundary = next(boundaries, None)
    for position in positions:
        share = 0
        while boundary and boundary < (position.lot_id, position.end):
            lot_id, start = boundary
            share += changes[boundary]
            if share < 0:
                raise ValueError("Prior credits exceed the original position balance")
            boundary = next(boundaries, None)
            assert boundary is not None
            spans.append(
                AllocationSpan(PositionRange(lot_id, start, boundary[1]), share)
            )
        # The end boundary closes this range before any later range starts.
        boundary = next(boundaries, None)
    return Allocation(original.currency, tuple(spans))


def credit_allocation(
    original: Allocation,
    positions: Sequence[PositionRange],
    *,
    previous_credits: Sequence[Allocation] = (),
    amount_minor_units: int | None = None,
) -> Allocation:
    """Reverse selected original shares, consuming oldest ordinal balances first."""
    if not positions:
        raise ValueError("A credit requires at least one position")
    balance = _remaining_allocation(original, previous_credits).for_positions(positions)
    remaining = balance.total_minor_units
    if amount_minor_units is not None:
        requested = checked_int64(amount_minor_units)
        if not 0 < requested <= remaining:
            raise ValueError("Credit must be positive and within the selected balance")
        remaining = requested
    spans: list[AllocationSpan] = []
    for span in balance.spans:
        share = span.minor_units_per_position
        if not remaining or not share:
            continue
        reversed_amount = min(remaining, span.total_minor_units)
        whole, partial = divmod(reversed_amount, share)
        position = span.positions
        end = position.start + whole
        if whole:
            spans.append(
                AllocationSpan(
                    PositionRange(position.lot_id, position.start, end), -share
                )
            )
        if partial:
            spans.append(
                AllocationSpan(PositionRange(position.lot_id, end, end + 1), -partial)
            )
        remaining -= reversed_amount
    return Allocation(
        original.currency, tuple(spans), AllocationMethod.ORIGINAL_BALANCE
    )
