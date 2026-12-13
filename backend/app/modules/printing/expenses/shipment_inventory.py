"""Ordinal custody shared by reservation, dispatch and physical return."""

from collections import defaultdict
from collections.abc import Sequence

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models.cost_lots import CostLot, LotState
from app.db.models.shipments import ClaimState, ShipmentClaim
from app.modules.printing.expenses.allocation import (
    PositionRange,
    ReturnedPositions,
    normalize_positions,
    select_positions,
)
from app.schemas.expenses import ShipmentDraft
from app.schemas.shipments import LotAvailability


def closed_lots(
    session: Session, lot_ids: set[int], *, lock: bool = False
) -> dict[int, CostLot]:
    # Every transition that changes claims takes these same parent locks before
    # reading occupancy. Under PostgreSQL READ COMMITTED the subsequent claim
    # SELECT sees the previous writer's commit, including newly inserted ranges.
    query = (
        select(CostLot)
        .where(col(CostLot.id).in_(lot_ids))
        .order_by(col(CostLot.id))
        .execution_options(populate_existing=True)
    )
    lots: dict[int, CostLot] = {}
    for row in session.exec(query.with_for_update() if lock else query):
        assert row.id is not None
        lots[row.id] = row
    if lots.keys() != lot_ids:
        raise OperationError("shipment_lot_not_found", kind=ErrorKind.NOT_FOUND)
    if any(lot.state != LotState.CLOSED for lot in lots.values()):
        raise OperationError("shipment_lot_not_closed", kind=ErrorKind.CONFLICT)
    return lots


def _position(claim: ShipmentClaim) -> PositionRange:
    return PositionRange(claim.lot_id, claim.start, claim.end)


def _lot_claims(session: Session, lot_ids: set[int]) -> list[ShipmentClaim]:
    return list(
        session.exec(
            select(ShipmentClaim)
            .where(col(ShipmentClaim.lot_id).in_(lot_ids))
            .order_by(col(ShipmentClaim.lot_id), col(ShipmentClaim.start))
            .execution_options(populate_existing=True)
        )
    )


def shipment_claims(session: Session, shipment_id: int) -> list[ShipmentClaim]:
    return list(
        session.exec(
            select(ShipmentClaim)
            .where(ShipmentClaim.shipment_id == shipment_id)
            .order_by(col(ShipmentClaim.lot_id), col(ShipmentClaim.start))
            .execution_options(populate_existing=True)
        )
    )


def _availability(lot: CostLot, claims: Sequence[ShipmentClaim]) -> LotAvailability:
    assert lot.id is not None
    counts: dict[ClaimState, int] = defaultdict(int)
    for claim in claims:
        counts[claim.state] += claim.end - claim.start
    committed = sum(counts.values())
    return LotAvailability(
        lot_id=lot.id,
        accepted=lot.accepted_units,
        reserved=counts[ClaimState.RESERVED],
        shipped=counts[ClaimState.SHIPPED],
        returned_unusable=counts[ClaimState.RETURNED_UNUSABLE],
        committed=committed,
        free=lot.accepted_units - committed,
    )


def lot_availability(session: Session, lot_id: int) -> LotAvailability:
    lot = closed_lots(session, {lot_id})[lot_id]
    return _availability(lot, _lot_claims(session, {lot_id}))


def validate_lot_currencies(draft: ShipmentDraft, lots: dict[int, CostLot]) -> None:
    if any(lot.currency != draft.currency for lot in lots.values()):
        raise OperationError("shipment_currency_mismatch", kind=ErrorKind.UNPROCESSABLE)


def selection(
    session: Session,
    draft: ShipmentDraft,
    lots: dict[int, CostLot],
    *,
    replacing: int | None = None,
) -> tuple[tuple[PositionRange, ...], tuple[LotAvailability, ...]]:
    requested = {item.lot_id: item.quantity for item in draft.items}
    claims_by_lot: dict[int, list[ShipmentClaim]] = defaultdict(list)
    for claim in _lot_claims(session, set(requested)):
        claims_by_lot[claim.lot_id].append(claim)

    positions: list[PositionRange] = []
    availability: list[LotAvailability] = []
    for lot_id in sorted(requested):
        lot = lots[lot_id]
        blocked = [
            claim for claim in claims_by_lot[lot_id] if claim.shipment_id != replacing
        ]
        current = _availability(lot, blocked)
        quantity = requested[lot_id]
        if quantity > current.free:
            raise OperationError(
                "shipment_insufficient_stock",
                kind=ErrorKind.CONFLICT,
                capacity={
                    **current.model_dump(),
                    "requested": quantity,
                },
            )
        positions.extend(
            select_positions(
                lot_id, lot.accepted_units, [_position(c) for c in blocked], quantity
            )
        )
        availability.append(current)
    return tuple(positions), tuple(availability)


def set_reservations(
    session: Session,
    shipment_id: int,
    previous: Sequence[ShipmentClaim],
    positions: Sequence[PositionRange],
) -> None:
    _replace_claims(session, shipment_id, previous, {ClaimState.RESERVED: positions})


def dispatch(session: Session, claims: Sequence[ShipmentClaim]) -> None:
    for claim in claims:
        claim.state = ClaimState.SHIPPED
        session.add(claim)


def returnable_positions(claims: Sequence[ShipmentClaim]) -> tuple[PositionRange, ...]:
    return normalize_positions(
        [_position(claim) for claim in claims if claim.state == ClaimState.SHIPPED]
    )


def apply_return(
    session: Session,
    shipment_id: int,
    claims: Sequence[ShipmentClaim],
    selection: ReturnedPositions,
) -> None:
    # A reusable return removes its claim. A discarded return keeps a claim
    # so it cannot be selected by a new shipment. Both leave the issue receipt intact.
    discarded = [
        _position(claim)
        for claim in claims
        if claim.state == ClaimState.RETURNED_UNUSABLE
    ]
    discarded.extend(_subtract(selection.returned, selection.restocked))
    _replace_claims(
        session,
        shipment_id,
        claims,
        {
            ClaimState.SHIPPED: _subtract(
                returnable_positions(claims), selection.returned
            ),
            ClaimState.RETURNED_UNUSABLE: normalize_positions(discarded),
        },
    )


def _replace_claims(
    session: Session,
    shipment_id: int,
    previous: Sequence[ShipmentClaim],
    replacements: dict[ClaimState, Sequence[PositionRange]],
) -> None:
    for claim in previous:
        session.delete(claim)
    session.flush()  # A replacement may reuse an existing range start.
    for state, positions in replacements.items():
        session.add_all(
            ShipmentClaim(
                lot_id=position.lot_id,
                start=position.start,
                end=position.end,
                shipment_id=shipment_id,
                state=state,
            )
            for position in positions
        )


def _subtract(
    positions: Sequence[PositionRange], removed: Sequence[PositionRange]
) -> tuple[PositionRange, ...]:
    """Subtract normalized subranges from normalized ranges."""
    cuts = iter(removed)
    cut = next(cuts, None)
    result: list[PositionRange] = []
    for position in positions:
        start = position.start
        while cut is not None and (cut.lot_id, cut.start) < (
            position.lot_id,
            position.end,
        ):
            if start < cut.start:
                result.append(PositionRange(position.lot_id, start, cut.start))
            start = cut.end
            cut = next(cuts, None)
        if start < position.end:
            result.append(PositionRange(position.lot_id, start, position.end))
    return tuple(result)
