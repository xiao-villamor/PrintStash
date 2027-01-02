"""Administrative custody of costs from draft selection to frozen receipt."""

import hashlib
import json
from collections.abc import Callable, Collection
from decimal import Decimal
from typing import cast

from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError
from sqlalchemy import and_, func
from sqlalchemy.orm import QueryableAttribute, load_only
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    SENTINEL_MODEL_HASH,
    AnalyticsFactKind,
    Model,
    MultipartBuild,
    MultipartBuildAttempt,
    MultipartBuildPart,
    Printer,
    User,
)
from app.db.models.cost_lots import (
    CostLot,
    CostLotAttempt,
    CostLotCommand,
    LotAction,
    LotState,
)
from app.db.models.production_attempts import ProductionAttempt
from app.db.models.shipments import ShipmentClaim
from app.db.models.types import AttemptOutcome
from app.db.scopes import live
from app.db.text_search import contains_text
from app.db.transactions import begin_write, read_snapshot, rollback_on_failure
from app.modules.analytics.outbox import record_cost_changes
from app.modules.printing.expenses.allocation import (
    ALLOCATION_VERSION,
    AllocationMethod,
)
from app.modules.printing.expenses.calculation import (
    CALCULATION_VERSION,
    CalculatedExpense,
    LotCost,
    calculate_lot,
    piece_cost,
)
from app.modules.printing.expenses.charges import AttemptCharge
from app.modules.printing.expenses.currencies import currency_for
from app.modules.printing.expenses.lot_output import output_evidence
from app.modules.printing.expenses.money import Money
from app.modules.printing.production_attempts import TERMINAL, attempt_outcome
from app.schemas.cost_lots import (
    CandidatePage,
    LotAttemptCharge,
    LotAttemptLabel,
    LotCandidate,
    LotClose,
    LotConfirmedOutput,
    LotDraft,
    LotExpenseRead,
    LotOutputConfirm,
    LotPage,
    LotPatch,
    LotPositionShare,
    LotPreview,
    LotRead,
    LotReceipt,
    LotReviewCommand,
    LotReviewData,
    LotSummary,
    LotVersion,
)

_CHARGE_BREAKDOWN = TypeAdapter(dict[str, JsonValue])


def _conflict(code: str) -> OperationError:
    return OperationError(code, kind=ErrorKind.CONFLICT)


def _require_admin(session: Session, actor: User, *, lock: bool = False) -> int:
    query = select(col(User.id)).where(
        User.id == actor.id,
        User.auth_version == actor.auth_version,
        User.is_superuser,
        User.is_active,
        live(User),
    )
    identity = session.exec(query.with_for_update() if lock else query).one_or_none()
    if identity is None:
        raise OperationError("admin_required", kind=ErrorKind.FORBIDDEN)
    return identity


def _lot(session: Session, lot_id: int, *, lock: bool = False) -> CostLot:
    row = session.get(CostLot, lot_id, with_for_update=lock, populate_existing=True)
    if row is None:
        raise OperationError("cost_lot_not_found", kind=ErrorKind.NOT_FOUND)
    return row


def _assignments(session: Session, lot_id: int) -> list[CostLotAttempt]:
    return list(
        session.exec(
            select(CostLotAttempt)
            .where(CostLotAttempt.lot_id == lot_id)
            .order_by(col(CostLotAttempt.attempt_id))
            .execution_options(populate_existing=True)
        )
    )


# External prints point at a sentinel model that is not part of the library.
_library_model = and_(
    col(Model.id) == col(ProductionAttempt.model_id),
    col(Model.hash) != SENTINEL_MODEL_HASH,
)


def _committed_units(session: Session, lot_ids: Collection[int]) -> dict[int, int]:
    """Pieces each lot has reserved, shipped or lost to unusable returns."""
    if not lot_ids:
        return {}
    rows = session.exec(
        select(
            col(ShipmentClaim.lot_id),
            func.sum(col(ShipmentClaim.end) - col(ShipmentClaim.start)),
        )
        .where(col(ShipmentClaim.lot_id).in_(lot_ids))
        .group_by(col(ShipmentClaim.lot_id))
    ).all()
    return {lot_id: int(units) for lot_id, units in rows}


def _summary(lot: CostLot, committed: int) -> LotSummary:
    assert lot.id is not None
    total = (
        Money(lot.currency, lot.total_micros) if lot.total_micros is not None else None
    )
    closed = lot.state == LotState.CLOSED
    per_piece = (
        piece_cost(total, lot.accepted_units) if closed and total is not None else None
    )
    return LotSummary(
        id=lot.id,
        reference=lot.reference,
        currency=lot.currency,
        accepted_units=lot.accepted_units,
        state=lot.state,
        version=lot.version,
        total=_money_text(total) if total is not None else None,
        cost_per_unit=_money_text(per_piece) if per_piece is not None else None,
        # Same count as shipment availability: only free pieces can ship.
        available_units=lot.accepted_units - committed if closed else None,
        build_id=lot.build_id,
        closed_at=ensure_utc(lot.closed_at) if lot.closed_at else None,
        created_at=ensure_utc(lot.created_at),
    )


def _labels(
    session: Session, attempt_ids: Collection[int]
) -> tuple[LotAttemptLabel, ...]:
    """Current names for display. Receipts keep IDs so renames never change a hash."""
    if not attempt_ids:
        return ()
    rows = session.exec(
        select(
            col(ProductionAttempt.id),
            col(ProductionAttempt.remote_filename),
            col(Model.name),
            col(Printer.name),
        )
        .outerjoin(Model, _library_model)
        .outerjoin(Printer, col(Printer.id) == col(ProductionAttempt.printer_id))
        .where(col(ProductionAttempt.id).in_(attempt_ids))
        .order_by(col(ProductionAttempt.id))
    ).all()
    labels = []
    for attempt_id, file_name, model_name, printer_name in rows:
        assert attempt_id is not None
        labels.append(
            LotAttemptLabel(
                attempt_id=attempt_id,
                model_name=model_name,
                printer_name=printer_name,
                file_name=file_name,
            )
        )
    return tuple(labels)


def _read(session: Session, lot: CostLot, assignments: list[CostLotAttempt]) -> LotRead:
    assert lot.id is not None
    draft = _draft(lot, assignments)
    receipt = (
        LotReceipt.model_validate(lot.receipt) if lot.receipt is not None else None
    )
    confirmation = (
        LotConfirmedOutput.model_validate(lot.confirmation)
        if lot.confirmation is not None
        else None
    )
    shown = set(draft.attempt_ids)
    for output in (receipt, confirmation):
        if output is not None:
            shown.update(attempt.attempt_id for attempt in output.evidence.attempts)
    committed = _committed_units(session, (lot.id,)).get(lot.id, 0)
    return LotRead(
        **_summary(lot, committed).model_dump(),
        attempt_ids=draft.attempt_ids,
        lot_lines=draft.lot_lines,
        piece_lines=draft.piece_lines,
        confirmation=confirmation,
        receipt=receipt,
        attempt_labels=_labels(session, shown),
    )


def page(session: Session, actor: User, cursor: int, limit: int) -> LotPage:
    with read_snapshot(session):
        _require_admin(session, actor)
        rows = session.exec(
            select(CostLot)
            .options(
                load_only(
                    *cast(
                        tuple[QueryableAttribute, ...],
                        (
                            CostLot.id,
                            CostLot.reference,
                            CostLot.currency,
                            CostLot.accepted_units,
                            CostLot.state,
                            CostLot.version,
                            CostLot.total_micros,
                            CostLot.build_id,
                            CostLot.closed_at,
                            CostLot.created_at,
                        ),
                    )
                )
            )
            .where(col(CostLot.id) > cursor)
            .order_by(col(CostLot.id))
            .limit(limit + 1)
        ).all()
        page_rows = rows[:limit]
        committed = _committed_units(
            session, [row.id for row in page_rows if row.id is not None]
        )
        return LotPage(
            items=[_summary(row, committed.get(row.id or 0, 0)) for row in page_rows],
            next_cursor=rows[limit - 1].id if len(rows) > limit else None,
        )


def get(session: Session, actor: User, lot_id: int) -> LotRead:
    with read_snapshot(session):
        _require_admin(session, actor)
        return _read(session, _lot(session, lot_id), _assignments(session, lot_id))


def _digest(payload: dict) -> str:
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def _write(
    session: Session,
    actor: User,
    action: LotAction,
    owner_id: int | None,
    payload: BaseModel,
    key: str,
    apply: Callable[[CostLot | None, int], LotRead],
) -> LotRead:
    with rollback_on_failure(session):
        begin_write(session, immediate=True)
        actor_id = _require_admin(session, actor, lock=True)
        # One actor row serializes create replays before the lot has an ID.
        lot = _lot(session, owner_id, lock=True) if owner_id is not None else None
        digest = _digest(payload.model_dump(mode="json", exclude_unset=True))
        previous = session.exec(
            select(CostLotCommand).where(
                CostLotCommand.actor_id == actor_id,
                CostLotCommand.operation == action,
                CostLotCommand.owner_id == owner_id,
                CostLotCommand.idempotency_key == key,
            )
        ).one_or_none()
        if previous is not None:
            if previous.request_digest != digest:
                raise _conflict("cost_lot_idempotency_conflict")
            result = LotRead.model_validate(previous.receipt)
            session.rollback()
            return result
        result = apply(lot, actor_id)
        session.add(
            CostLotCommand(
                actor_id=actor_id,
                operation=action,
                owner_id=owner_id,
                lot_id=result.id,
                idempotency_key=key,
                request_digest=digest,
                receipt=result.model_dump(mode="json"),
            )
        )
        session.commit()
        return result


def _require_draft(lot: CostLot, version: int | None = None) -> None:
    if lot.state != LotState.DRAFT:
        raise _conflict("cost_lot_not_draft")
    if version is not None and lot.version != version:
        raise _conflict("cost_lot_version_conflict")


def _builds(
    session: Session, *ids: int | None, lock: bool
) -> dict[int, MultipartBuild]:
    requested = {identity for identity in ids if identity is not None}
    if not requested:
        return {}
    query = (
        select(MultipartBuild)
        .where(col(MultipartBuild.id).in_(requested))
        .order_by(col(MultipartBuild.id))
        .execution_options(populate_existing=True)
    )
    builds = {
        row.id: row
        for row in session.exec(query.with_for_update() if lock else query)
        if row.id is not None
    }
    if builds.keys() != requested:
        raise OperationError("cost_lot_build_not_found", kind=ErrorKind.NOT_FOUND)
    return builds


def _draft(lot: CostLot, assignments: list[CostLotAttempt]) -> LotDraft:
    return LotDraft.model_validate(
        {
            "reference": lot.reference,
            "currency": lot.currency,
            "build_id": lot.build_id,
            "attempt_ids": [link.attempt_id for link in assignments],
            "lot_lines": lot.lot_lines,
            "piece_lines": lot.piece_lines,
        }
    )


def _set_draft(
    session: Session,
    lot: CostLot,
    previous: list[CostLotAttempt],
    draft: LotDraft,
) -> list[CostLotAttempt]:
    currency_for(draft.currency)
    _calculate(draft, 0, [])
    _builds(session, lot.build_id, draft.build_id, lock=True)
    if draft.build_id is not None:
        current_owner = session.exec(
            select(col(CostLot.id)).where(
                CostLot.build_id == draft.build_id,
                CostLot.state != LotState.ARCHIVED,
            )
        ).one_or_none()
        if current_owner is not None and current_owner != lot.id:
            raise _conflict("cost_lot_build_assigned")

    existing = {link.attempt_id: link for link in previous}
    selected = set(draft.attempt_ids)
    # Lock old and new claims together, ordered by physical identity, before
    # looking up any assignments. The unique DB index also protects the rule.
    rows = session.exec(
        select(ProductionAttempt)
        .where(col(ProductionAttempt.id).in_(selected | existing.keys()))
        .order_by(col(ProductionAttempt.id))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    attempts = [row for row in rows if row.id in selected]
    if len(attempts) != len(selected):
        raise OperationError("cost_lot_attempt_not_found", kind=ErrorKind.NOT_FOUND)
    if draft.build_id is None and len({row.model_id for row in attempts}) > 1:
        raise OperationError("cost_lot_multiple_products", kind=ErrorKind.UNPROCESSABLE)

    if (
        session.exec(
            select(col(CostLotAttempt.attempt_id))
            .where(
                col(CostLotAttempt.attempt_id).in_(selected),
                col(CostLotAttempt.active),
                col(CostLotAttempt.lot_id).is_distinct_from(lot.id),
            )
            .limit(1)
        ).first()
        is not None
    ):
        raise _conflict("cost_lot_attempt_assigned")

    if selected != existing.keys() or draft.build_id != lot.build_id:
        lot.confirmation = None
        lot.accepted_units = 0

    stored = draft.model_dump(mode="json")
    lot.reference = draft.reference
    lot.currency = draft.currency
    lot.build_id = draft.build_id
    lot.lot_lines = stored["lot_lines"]
    lot.piece_lines = stored["piece_lines"]
    session.add(lot)
    session.flush()
    assert lot.id is not None

    for attempt_id in existing.keys() - selected:
        session.delete(existing[attempt_id])
    links = []
    for attempt_id in sorted(selected):
        link = existing.get(attempt_id)
        if link is None:
            link = CostLotAttempt(lot_id=lot.id, attempt_id=attempt_id)
            session.add(link)
        links.append(link)
    return links


def create(session: Session, actor: User, payload: LotDraft, key: str) -> LotRead:
    def apply(_: CostLot | None, _actor_id: int) -> LotRead:
        lot = CostLot(reference=payload.reference, currency=payload.currency)
        return _read(session, lot, _set_draft(session, lot, [], payload))

    return _write(session, actor, LotAction.CREATE, None, payload, key, apply)


def patch(
    session: Session, actor: User, lot_id: int, payload: LotPatch, key: str
) -> LotRead:
    def apply(lot: CostLot | None, _actor_id: int) -> LotRead:
        assert lot is not None
        _require_draft(lot, payload.version)
        links = _assignments(session, lot_id)
        draft = _draft(lot, links)
        try:
            revised = LotDraft.model_validate(
                draft.model_dump()
                | payload.model_dump(exclude_unset=True, exclude={"version"})
            )
        except ValidationError as error:
            raise OperationError(
                "cost_lot_invalid_draft", kind=ErrorKind.UNPROCESSABLE
            ) from error
        lot.version += 1
        return _read(session, lot, _set_draft(session, lot, links, revised))

    return _write(session, actor, LotAction.PATCH, lot_id, payload, key, apply)


def _money_text(money: Money) -> str:
    return format(money.decimal, "f")


def _calculated_line(result: CalculatedExpense) -> LotExpenseRead:
    return LotExpenseRead(line=result.line, amount=_money_text(result.amount))


def _calculate(draft: LotDraft, accepted_units: int, known: list[Money]) -> LotCost:
    try:
        return calculate_lot(
            draft.currency,
            accepted_units,
            known,
            lot_lines=draft.lot_lines,
            piece_lines=draft.piece_lines,
        )
    except ValueError as error:
        raise OperationError(
            "cost_lot_invalid_expenses", kind=ErrorKind.UNPROCESSABLE
        ) from error


def _known_attempt_cost(charge: AttemptCharge) -> Money | None:
    if charge.currency is None:
        return None
    if charge.total_micros is not None:
        return Money(charge.currency, charge.total_micros)
    # The receipt owns evidence for a partial subtotal. An absent subtotal
    # contributes no known amount, while an explicit zero remains known.
    subtotal = charge.breakdown.get("subtotal")
    if isinstance(subtotal, str):
        return Money.from_decimal(charge.currency, Decimal(subtotal))
    return None


def _review(
    session: Session,
    lot: CostLot,
    links: list[CostLotAttempt],
    *,
    lock: bool,
) -> LotPreview:
    from app.modules.printing.expenses.attempt_receipts import charge_for

    assert lot.id is not None
    draft = _draft(lot, links)
    currency = currency_for(lot.currency)
    build = (
        _builds(session, lot.build_id, lock=lock).get(lot.build_id)
        if lot.build_id is not None
        else None
    )
    evidence = output_evidence(session, draft.attempt_ids, build, lock=lock)
    confirmed = (
        LotConfirmedOutput.model_validate(lot.confirmation)
        if lot.confirmation is not None
        else None
    )
    if evidence.blockers or (confirmed is not None and confirmed.evidence != evidence):
        confirmed = None

    charges = []
    known: list[Money] = []
    missing = set(evidence.blockers)
    if confirmed is None:
        missing.add("cost_lot_output_unconfirmed")
    for attempt in evidence.attempts:
        charge = charge_for(session, attempt.attempt_id)
        if charge.attempt_id != attempt.attempt_id:
            raise RuntimeError(
                "Attempt receipt identity differs from requested physical attempt"
            )
        charges.append(
            LotAttemptCharge(
                attempt_id=charge.attempt_id,
                version=charge.version,
                currency=charge.currency,
                total=format(Decimal(f"{charge.total_micros}e-6"), "f")
                if charge.total_micros is not None
                else None,
                estimated=charge.estimated,
                missing=charge.missing,
                breakdown=_CHARGE_BREAKDOWN.validate_python(charge.breakdown),
            )
        )
        missing.update(charge.missing)
        if charge.currency is not None and charge.currency != lot.currency:
            missing.add("cost_lot_currency_mismatch")
            continue
        if charge.currency is None or charge.total_micros is None:
            missing.add("cost_lot_attempt_cost_missing")
        amount = _known_attempt_cost(charge)
        if amount is not None:
            known.append(amount)

    accepted = confirmed.accepted_units if confirmed is not None else 0
    calculated = _calculate(draft, accepted, known)
    complete = not missing
    allocation = (
        calculated.allocate(lot.id, currency) if complete and accepted else None
    )
    review = LotReviewData(
        id=lot.id,
        version=lot.version,
        reference=lot.reference,
        currency=lot.currency,
        currency_exponent=currency.exponent,
        calculation_version=CALCULATION_VERSION,
        allocation_version=ALLOCATION_VERSION,
        allocation_method=AllocationMethod.QUOTIENT_REMAINDER,
        evidence=evidence,
        output_confirmed=confirmed is not None,
        produced_units=confirmed.produced_units if confirmed is not None else None,
        accepted_units=confirmed.accepted_units if confirmed is not None else None,
        rejected_units=confirmed.rejected_units if confirmed is not None else None,
        attempts=tuple(charges),
        lot_lines=tuple(
            _calculated_line(line) for line in calculated.lot_expenses.lines
        ),
        piece_lines=tuple(
            _calculated_line(line) for line in calculated.piece_expenses.lines
        )
        if confirmed is not None
        else tuple(
            LotExpenseRead(line=line, amount=None) for line in draft.piece_lines
        ),
        missing=tuple(sorted(missing)),
        known_subtotal=_money_text(calculated.total)
        if known or draft.lot_lines or (confirmed is not None and draft.piece_lines)
        else None,
        total=_money_text(calculated.total) if complete else None,
        estimated=any(charge.estimated for charge in charges),
        loss=complete and accepted == 0,
        cost_per_unit=_money_text(calculated.cost_per_piece)
        if complete and calculated.cost_per_piece is not None
        else None,
        positions=tuple(
            LotPositionShare(
                start=span.positions.start,
                end=span.positions.end,
                minor_units_per_position=str(span.minor_units_per_position),
            )
            for span in allocation.spans
        )
        if allocation is not None
        else (),
        posted_minor_units=str(allocation.total_minor_units)
        if allocation is not None
        else None,
        rounding_adjustment=_money_text(
            Money(lot.currency, currency.rounding_adjustment_micros(calculated.total))
        )
        if allocation is not None
        else None,
    )
    return LotPreview(
        **review.model_dump(), preview_hash=_digest(review.model_dump(mode="json"))
    )


def preview(session: Session, actor: User, lot_id: int) -> LotPreview:
    with read_snapshot(session):
        _require_admin(session, actor)
        lot = _lot(session, lot_id)
        _require_draft(lot)
        return _review(session, lot, _assignments(session, lot_id), lock=False)


def _check_review(
    session: Session,
    lot: CostLot,
    links: list[CostLotAttempt],
    payload: LotReviewCommand,
) -> LotPreview:
    _require_draft(lot, payload.version)
    review = _review(session, lot, links, lock=True)
    if review.preview_hash != payload.preview_hash:
        raise _conflict("cost_lot_preview_changed")
    return review


def confirm_output(
    session: Session,
    actor: User,
    lot_id: int,
    payload: LotOutputConfirm,
    key: str,
) -> LotRead:
    def apply(lot: CostLot | None, actor_id: int) -> LotRead:
        assert lot is not None
        links = _assignments(session, lot_id)
        review = _check_review(session, lot, links, payload)
        if review.evidence.blockers:
            raise _conflict(review.evidence.blockers[0])
        assembly = review.evidence.assembly
        if (
            assembly is not None
            and payload.produced_units > assembly.max_complete_units
        ):
            raise _conflict("cost_lot_build_output_exceeded")

        confirmation = LotConfirmedOutput(
            produced_units=payload.produced_units,
            accepted_units=payload.accepted_units,
            rejected_units=payload.produced_units - payload.accepted_units,
            confirmed_by=actor_id,
            confirmed_at=ensure_utc(utcnow()),
            evidence=review.evidence,
        )
        lot.confirmation = confirmation.model_dump(mode="json")
        lot.accepted_units = payload.accepted_units
        lot.version += 1
        session.add(lot)
        return _read(session, lot, links)

    return _write(session, actor, LotAction.CONFIRM_OUTPUT, lot_id, payload, key, apply)


def close(
    session: Session, actor: User, lot_id: int, payload: LotClose, key: str
) -> LotRead:
    def apply(lot: CostLot | None, actor_id: int) -> LotRead:
        assert lot is not None
        links = _assignments(session, lot_id)
        review = _check_review(session, lot, links, payload)
        if review.total is None:
            raise _conflict("cost_lot_incomplete")
        if review.estimated and not payload.accept_estimates:
            raise _conflict("cost_lot_estimates_require_acceptance")

        lot.state = LotState.CLOSED
        lot.version += 1
        lot.total_micros = Money.from_decimal(
            lot.currency, Decimal(review.total)
        ).micros
        lot.closed_at = utcnow()
        lot.receipt = LotReceipt(
            **review.model_dump(),
            closed_by=actor_id,
            closed_at=ensure_utc(lot.closed_at),
            accepted_estimates=payload.accept_estimates,
        ).model_dump(mode="json")
        for link, charge in zip(links, review.attempts, strict=True):
            assert (
                link.attempt_id == charge.attempt_id
                and charge.currency is not None
                and charge.total is not None
            )
            link.currency = charge.currency
            link.total_micros = Money.from_decimal(
                charge.currency, Decimal(charge.total)
            ).micros
            link.receipt = charge.model_dump(mode="json")
            session.add(link)
        session.add(lot)
        record_cost_changes(session, AnalyticsFactKind.COST_LOT, [lot_id])
        return _read(session, lot, links)

    return _write(session, actor, LotAction.CLOSE, lot_id, payload, key, apply)


def archive(
    session: Session, actor: User, lot_id: int, payload: LotVersion, key: str
) -> LotRead:
    def apply(lot: CostLot | None, _actor_id: int) -> LotRead:
        assert lot is not None
        _require_draft(lot, payload.version)
        _builds(session, lot.build_id, lock=True)
        links = _assignments(session, lot_id)
        # Release in the same locking order used when another lot saves a draft.
        session.exec(
            select(col(ProductionAttempt.id))
            .where(col(ProductionAttempt.id).in_([link.attempt_id for link in links]))
            .order_by(col(ProductionAttempt.id))
            .with_for_update()
        ).all()
        for link in links:
            link.active = False
            session.add(link)
        lot.state = LotState.ARCHIVED
        lot.version += 1
        session.add(lot)
        return _read(session, lot, links)

    return _write(session, actor, LotAction.ARCHIVE, lot_id, payload, key, apply)


def candidates(
    session: Session,
    actor: User,
    cursor: int,
    limit: int,
    q: str | None,
    lot_id: int | None,
) -> CandidatePage:
    """Discovery is advisory. Only the locked draft write can claim an attempt."""
    with read_snapshot(session):
        _require_admin(session, actor)
        occupied = select(CostLotAttempt.attempt_id).where(
            col(CostLotAttempt.active),
            col(CostLotAttempt.attempt_id) == col(ProductionAttempt.id),
            col(CostLotAttempt.lot_id).is_distinct_from(lot_id),
        )
        assembly = (
            select(MultipartBuildPart.build_id)
            .join(
                MultipartBuildAttempt,
                col(MultipartBuildAttempt.part_id) == col(MultipartBuildPart.id),
            )
            .where(
                col(MultipartBuildAttempt.historical_job_id)
                == col(ProductionAttempt.historical_job_id)
            )
            .order_by(col(MultipartBuildAttempt.id).desc())
            .limit(1)
            .scalar_subquery()
        )
        query = (
            select(
                ProductionAttempt,
                assembly.label("build_id"),
                col(Model.name),
                col(Printer.name),
            )
            .outerjoin(Model, _library_model)
            .outerjoin(Printer, col(Printer.id) == col(ProductionAttempt.printer_id))
            .where(col(ProductionAttempt.state).in_(TERMINAL), ~occupied.exists())
        )
        if q:
            query = query.where(
                contains_text(col(ProductionAttempt.remote_filename), q)
            )
        if cursor:
            query = query.where(col(ProductionAttempt.id) < cursor)
        rows = session.exec(
            query.order_by(col(ProductionAttempt.id).desc()).limit(limit + 1)
        ).all()
        items = []
        for attempt, build_id, model_name, printer_name in rows[:limit]:
            assert attempt.id is not None
            items.append(
                LotCandidate(
                    id=attempt.id,
                    historical_job_id=attempt.historical_job_id,
                    ordinal=attempt.ordinal,
                    model_id=attempt.model_id,
                    model_name=model_name,
                    remote_filename=attempt.remote_filename,
                    printer_id=attempt.printer_id,
                    printer_name=printer_name,
                    state=attempt.state,
                    outcome_unknown=attempt_outcome(attempt.state, attempt.error)
                    is AttemptOutcome.UNKNOWN,
                    finished_at=ensure_utc(attempt.finished_at)
                    if attempt.finished_at
                    else None,
                    build_id=build_id,
                )
            )
        return CandidatePage(
            items=items, next_cursor=items[-1].id if len(rows) > limit else None
        )
