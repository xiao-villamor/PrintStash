"""Transactional shipment commands and administrative reads."""

from typing import TypeVar

from pydantic import ValidationError
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import AnalyticsFactKind, User
from app.db.models.expense_catalog import ExpenseScope
from app.db.models.shipments import (
    Shipment,
    ShipmentAction,
    ShipmentCommand,
    ShipmentRevision,
    ShipmentState,
)
from app.db.scopes import live
from app.db.transactions import begin_write, read_snapshot, rollback_on_failure
from app.modules.analytics.outbox import record_cost_changes
from app.modules.printing.expenses import shipment_inventory as inventory
from app.modules.printing.expenses import shipment_receipts as receipts
from app.modules.printing.expenses.allocation import ReturnedPositions, return_positions
from app.modules.printing.expenses.calculation import compose_expenses
from app.modules.printing.expenses.currencies import currency_for
from app.schemas.expenses import ShipmentDraft
from app.schemas.shipments import (
    CreditEffect,
    CreditShipment,
    IssuedAllocation,
    LotAvailability,
    MonetaryCorrection,
    PhysicalReturn,
    PreviewRequest,
    Replacement,
    ReplaceShipment,
    ReturnEffect,
    ReturnShipment,
    ShipmentAllocation,
    ShipmentChange,
    ShipmentConfirmation,
    ShipmentHistory,
    ShipmentPage,
    ShipmentPatch,
    ShipmentPreview,
    ShipmentRead,
    ShipmentReview,
    ShipmentSummary,
    ShipmentVersion,
)

Command = (
    ShipmentDraft
    | ShipmentPatch
    | ShipmentVersion
    | ShipmentConfirmation
    | ReplaceShipment
    | CreditShipment
    | ReturnShipment
)
ReceiptEffect = TypeVar("ReceiptEffect", ShipmentAllocation, ReturnEffect, CreditEffect)


def _require_admin(session: Session, actor: User, *, lock: bool = False) -> int:
    query = select(col(User.id)).where(
        User.id == actor.id,
        User.auth_version == actor.auth_version,
        User.is_superuser,
        User.is_active,
        live(User),
    )
    actor_id = session.exec(query.with_for_update() if lock else query).one_or_none()
    if actor_id is None:
        raise OperationError("admin_required", kind=ErrorKind.FORBIDDEN)
    return actor_id


def _shipment(session: Session, shipment_id: int, *, lock: bool = False) -> Shipment:
    shipment = session.get(
        Shipment, shipment_id, with_for_update=lock, populate_existing=True
    )
    if shipment is None:
        raise OperationError("shipment_not_found", kind=ErrorKind.NOT_FOUND)
    return shipment


def _revision(session: Session, shipment_id: int, version: int) -> ShipmentRead:
    row = session.get(ShipmentRevision, (shipment_id, version))
    if row is None:
        raise RuntimeError("Shipment is missing its immutable revision")
    return ShipmentRead.model_validate(row.receipt)


def _summary(row: Shipment) -> ShipmentSummary:
    assert row.id is not None
    return ShipmentSummary(
        id=row.id,
        version=row.version,
        state=row.state,
        reference=row.reference,
        currency=row.currency,
        created_at=ensure_utc(row.created_at),
        dispatched_at=ensure_utc(row.dispatched_at)
        if row.dispatched_at is not None
        else None,
    )


def page(session: Session, actor: User, cursor: int, limit: int) -> ShipmentPage:
    with read_snapshot(session):
        _require_admin(session, actor)
        rows = session.exec(
            select(Shipment)
            .where(col(Shipment.id) > cursor)
            .order_by(col(Shipment.id))
            .limit(limit + 1)
        ).all()
        return ShipmentPage(
            items=[_summary(row) for row in rows[:limit]],
            next_cursor=rows[limit - 1].id if len(rows) > limit else None,
        )


def get(session: Session, actor: User, shipment_id: int) -> ShipmentRead:
    with read_snapshot(session):
        _require_admin(session, actor)
        return _revision(session, shipment_id, _shipment(session, shipment_id).version)


def history(
    session: Session, actor: User, shipment_id: int, cursor: int, limit: int
) -> ShipmentHistory:
    with read_snapshot(session):
        _require_admin(session, actor)
        _shipment(session, shipment_id)
        revisions = session.exec(
            select(ShipmentRevision)
            .where(
                ShipmentRevision.shipment_id == shipment_id,
                ShipmentRevision.version > cursor,
            )
            .order_by(col(ShipmentRevision.version))
            .limit(limit + 1)
        ).all()
        return ShipmentHistory(
            items=[
                ShipmentRead.model_validate(row.receipt) for row in revisions[:limit]
            ],
            next_cursor=revisions[limit - 1].version
            if len(revisions) > limit
            else None,
        )


def availability(session: Session, actor: User, lot_id: int) -> LotAvailability:
    with read_snapshot(session):
        _require_admin(session, actor)
        return inventory.lot_availability(session, lot_id)


def _draft(current: ShipmentRead) -> ShipmentDraft:
    return ShipmentDraft(
        currency=current.currency,
        reference=current.reference,
        items=current.items,
        lines=current.lines,
    )


def _lot_ids(draft: ShipmentDraft) -> set[int]:
    return {item.lot_id for item in draft.items}


def _validate_draft(session: Session, draft: ShipmentDraft) -> None:
    currency_for(draft.currency)
    inventory.validate_lot_currencies(
        draft, inventory.closed_lots(session, _lot_ids(draft))
    )
    try:
        compose_expenses(draft.currency, ExpenseScope.SHIPMENT, draft.lines)
    except ValueError as error:
        raise OperationError(
            "shipment_invalid_cost", kind=ErrorKind.UNPROCESSABLE
        ) from error


def _require_state(current: ShipmentRead, *states: ShipmentState) -> None:
    if current.state not in states:
        raise OperationError("shipment_invalid_state", kind=ErrorKind.CONFLICT)


def _require_receipt(current: ShipmentRead) -> IssuedAllocation:
    if current.receipt is None:
        raise RuntimeError("Shipment is missing its issued allocation")
    return current.receipt


def _credit_history(session: Session, shipment_id: int) -> list[CreditEffect]:
    rows = session.exec(
        select(ShipmentRevision)
        .where(
            ShipmentRevision.shipment_id == shipment_id,
            ShipmentRevision.operation == ShipmentAction.CREDIT,
        )
        .order_by(col(ShipmentRevision.version))
    )
    result = []
    for row in rows:
        effect = ShipmentRead.model_validate(row.receipt).change.adjustment
        assert isinstance(effect, CreditEffect)
        result.append(effect)
    return result


def _review(
    session: Session,
    current: ShipmentRead,
    request: PreviewRequest | None,
    *,
    lock: bool = False,
) -> ShipmentPreview:
    available = ()
    if isinstance(request, PhysicalReturn):
        _require_state(current, ShipmentState.DISPATCHED)
        if lock:
            inventory.closed_lots(session, _lot_ids(_draft(current)), lock=True)
        try:
            returned = return_positions(
                inventory.returnable_positions(
                    inventory.shipment_claims(session, current.id)
                ),
                receipts.positions(request.returned),
                receipts.positions(request.restocked),
            )
        except ValueError as error:
            raise OperationError(
                "shipment_invalid_return", kind=ErrorKind.CONFLICT
            ) from error
        effect = receipts.returned_effect(returned)
    elif isinstance(request, MonetaryCorrection):
        _require_state(current, ShipmentState.DISPATCHED)
        effect = receipts.calculate_credits(
            _require_receipt(current).allocation,
            request,
            _credit_history(session, current.id),
        )
    elif request is None and current.state == ShipmentState.RESERVED:
        effect = _require_receipt(current).allocation
    else:
        replacing = isinstance(request, Replacement)
        _require_state(
            current, ShipmentState.RESERVED if replacing else ShipmentState.DRAFT
        )
        draft = request.draft if replacing else _draft(current)
        selected_ids = _lot_ids(draft)
        lock_ids = (
            selected_ids | _lot_ids(_draft(current)) if replacing else selected_ids
        )
        lots = inventory.closed_lots(session, lock_ids, lock=lock)
        sources = {
            lot_id: lot for lot_id, lot in lots.items() if lot_id in selected_ids
        }
        inventory.validate_lot_currencies(draft, sources)
        selected, available = inventory.selection(
            session, draft, sources, replacing=current.id if replacing else None
        )
        effect = receipts.calculate(
            draft, currency_for(draft.currency), sources, selected
        )

    review = ShipmentReview(
        id=current.id, version=current.version, effect=effect, availability=available
    )
    # Bind the original request (including reasons, limits and draft inputs)
    # as well as the ordered positions, prices, lot versions and live balances.
    digest = receipts.digest_payload(
        {
            "review": review.model_dump(mode="json"),
            "request": request.model_dump(
                mode="json", exclude={"version", "preview_hash"}
            )
            if request is not None
            else None,
        }
    )
    return ShipmentPreview(
        id=review.id,
        version=review.version,
        effect=review.effect,
        availability=review.availability,
        preview_hash=digest,
    )


def preview(
    session: Session,
    actor: User,
    shipment_id: int,
    request: PreviewRequest | None = None,
) -> ShipmentPreview:
    with read_snapshot(session):
        _require_admin(session, actor)
        current = _revision(
            session, shipment_id, _shipment(session, shipment_id).version
        )
        return _review(session, current, request)


def _confirmed(
    review: ShipmentPreview, payload: ShipmentConfirmation, effect: type[ReceiptEffect]
) -> ReceiptEffect:
    if review.preview_hash != payload.preview_hash:
        raise OperationError("shipment_preview_changed", kind=ErrorKind.CONFLICT)
    assert isinstance(review.effect, effect)
    return review.effect


def _record(
    session: Session,
    shipment: Shipment,
    actor_id: int,
    action: ShipmentAction,
    draft: ShipmentDraft,
    *,
    issue: IssuedAllocation | None = None,
    reason: str | None = None,
    adjustment: ReturnEffect | CreditEffect | None = None,
    credited: int = 0,
) -> ShipmentRead:
    shipment.reference = draft.reference
    shipment.currency = draft.currency
    session.add(shipment)
    session.flush()
    result = ShipmentRead(
        **_summary(shipment).model_dump(),
        items=draft.items,
        lines=draft.lines,
        receipt=issue,
        change=ShipmentChange(
            operation=action,
            actor_id=actor_id,
            created_at=ensure_utc(utcnow()),
            previous_version=shipment.version - 1 if shipment.version > 1 else None,
            reason=reason,
            adjustment=adjustment,
        ),
        credited_minor_units=credited,
    )
    session.add(
        ShipmentRevision(
            shipment_id=result.id,
            version=result.version,
            operation=action,
            receipt=result.model_dump(mode="json", context="storage"),
        )
    )
    session.flush()
    record_cost_changes(session, AnalyticsFactKind.COST_SHIPMENT, [result.id])
    return result


def _apply(
    session: Session,
    actor_id: int,
    action: ShipmentAction,
    shipment: Shipment | None,
    payload: Command,
) -> ShipmentRead:
    if isinstance(payload, ShipmentDraft):
        assert shipment is None and action == ShipmentAction.CREATE
        _validate_draft(session, payload)
        shipment = Shipment(
            version=1,
            state=ShipmentState.DRAFT,
            reference=payload.reference,
            currency=payload.currency,
        )
        return _record(session, shipment, actor_id, action, payload)

    assert shipment is not None and shipment.id is not None
    current = _revision(session, shipment.id, shipment.version)
    if payload.version != current.version:
        raise OperationError(
            "shipment_version_conflict", kind=ErrorKind.PRECONDITION_FAILED
        )
    if action == ShipmentAction.CANCEL and current.state == ShipmentState.CANCELLED:
        return current

    draft = _draft(current)
    issue = current.receipt
    credited = current.credited_minor_units
    reason = None
    adjustment = None
    if isinstance(payload, ShipmentPatch):
        _require_state(current, ShipmentState.DRAFT)
        try:
            draft = ShipmentDraft.model_validate(
                draft.model_dump()
                | payload.model_dump(exclude_unset=True, exclude={"version"})
            )
        except ValidationError as error:
            raise OperationError(
                "shipment_invalid_draft", kind=ErrorKind.UNPROCESSABLE
            ) from error
        _validate_draft(session, draft)
    elif action in (ShipmentAction.RESERVE, ShipmentAction.REPLACE):
        assert isinstance(payload, ShipmentConfirmation)
        replacement = payload if isinstance(payload, ReplaceShipment) else None
        if action == ShipmentAction.RESERVE:
            _require_state(current, ShipmentState.DRAFT)
        review = _review(session, current, replacement, lock=True)
        allocation = _confirmed(review, payload, ShipmentAllocation)
        previous = inventory.shipment_claims(session, current.id) if replacement else ()
        inventory.set_reservations(
            session, current.id, previous, receipts.positions(allocation.positions)
        )
        shipment.state = ShipmentState.RESERVED
        issue = IssuedAllocation(
            issued_version=current.version + 1,
            preview_hash=review.preview_hash,
            allocation=allocation,
        )
        if replacement is not None:
            draft = replacement.draft
            reason = replacement.reason
    elif action == ShipmentAction.DISPATCH:
        assert isinstance(payload, ShipmentConfirmation)
        _require_state(current, ShipmentState.RESERVED)
        inventory.closed_lots(session, _lot_ids(draft), lock=True)
        _confirmed(_review(session, current, None), payload, ShipmentAllocation)
        inventory.dispatch(session, inventory.shipment_claims(session, current.id))
        shipment.state = ShipmentState.DISPATCHED
        shipment.dispatched_at = utcnow()
    elif action == ShipmentAction.CANCEL:
        _require_state(current, ShipmentState.DRAFT, ShipmentState.RESERVED)
        if current.state == ShipmentState.RESERVED:
            inventory.closed_lots(session, _lot_ids(draft), lock=True)
            inventory.set_reservations(
                session, current.id, inventory.shipment_claims(session, current.id), ()
            )
        shipment.state = ShipmentState.CANCELLED
        issue = None
    elif isinstance(payload, ReturnShipment):
        review = _review(session, current, payload, lock=True)
        adjustment = _confirmed(review, payload, ReturnEffect)
        inventory.apply_return(
            session,
            current.id,
            inventory.shipment_claims(session, current.id),
            ReturnedPositions(
                receipts.positions(adjustment.returned),
                receipts.positions(adjustment.restocked),
            ),
        )
        reason = payload.reason
    elif isinstance(payload, CreditShipment):
        review = _review(session, current, payload)
        adjustment = _confirmed(review, payload, CreditEffect)
        credited += -sum(credit.allocation.minor_units for credit in adjustment.credits)
        reason = payload.reason
    else:
        raise RuntimeError("Unhandled shipment command")
    shipment.version += 1
    return _record(
        session,
        shipment,
        actor_id,
        action,
        draft,
        issue=issue,
        reason=reason,
        adjustment=adjustment,
        credited=credited,
    )


def execute(
    session: Session,
    actor: User,
    action: ShipmentAction,
    shipment_id: int | None,
    payload: Command,
    key: str,
) -> ShipmentRead:
    with rollback_on_failure(session):
        begin_write(session, immediate=True)
        # Re-read authority under lock. This also serializes create replays
        # while there is no shipment row, without a shared global lock.
        actor_id = _require_admin(session, actor, lock=True)
        shipment = (
            _shipment(session, shipment_id, lock=True)
            if shipment_id is not None
            else None
        )
        digest = receipts.digest(payload, exclude_unset=True)
        previous = session.exec(
            select(ShipmentCommand).where(
                ShipmentCommand.actor_id == actor_id,
                ShipmentCommand.operation == action,
                ShipmentCommand.owner_id == shipment_id,
                ShipmentCommand.idempotency_key == key,
            )
        ).one_or_none()
        if previous is not None:
            if previous.request_digest != digest:
                raise OperationError(
                    "shipment_idempotency_conflict", kind=ErrorKind.CONFLICT
                )
            result = _revision(session, previous.shipment_id, previous.version)
            session.rollback()
            return result
        result = _apply(session, actor_id, action, shipment, payload)
        session.add(
            ShipmentCommand(
                actor_id=actor_id,
                operation=action,
                owner_id=shipment_id,
                shipment_id=result.id,
                version=result.version,
                idempotency_key=key,
                request_digest=digest,
            )
        )
        session.commit()
        return result
