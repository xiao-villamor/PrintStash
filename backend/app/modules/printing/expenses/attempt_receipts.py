"""Version physical attempts independently from the mutable print queue.

Snapshots retain their evidence even after fine-grained observations expire.
The execution row serializes all revisions, including the first one.
"""

import json
from decimal import ROUND_HALF_UP, Decimal
from hashlib import sha256

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import (
    AnalyticsFactKind,
    CollectionRole,
    File,
    Model,
    PrinterRole,
    PrintJob,
    PrintJobState,
    User,
)
from app.db.models.attempt_receipts import (
    AttemptReceipt,
    AttemptSettlement,
    ReceiptState,
)
from app.db.models.production_attempts import (
    MaterialExtractionState,
    ProductionAttempt,
    ProductionAttemptSource,
)
from app.db.scopes import live
from app.db.transactions import begin_write
from app.modules.analytics.outbox import record_cost_changes
from app.modules.identity import printer_rbac, rbac
from app.modules.printing.energy.attribution import Source
from app.modules.printing.expenses.attempt_costs import compose_attempt
from app.modules.printing.expenses.charges import AttemptCharge
from app.modules.printing.expenses.money import Money
from app.schemas.attempt_receipts import (
    AttemptPage,
    AttemptRead,
    EnergyRead,
    EnergySummary,
    ManualAmounts,
    ProviderField,
    ReceiptInput,
    ReceiptPage,
    ReceiptRead,
)


def _digest(data: object) -> str:
    return sha256(
        json.dumps(
            data, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def _conflict(code: str) -> OperationError:
    return OperationError(code, kind=ErrorKind.CONFLICT)


def _require_job(session: Session, actor: User, job_id: int) -> PrintJob:
    row = session.exec(
        select(PrintJob, Model)
        .join(Model, col(Model.id) == PrintJob.model_id)
        .join(File, col(File.id) == PrintJob.file_id)
        .where(
            PrintJob.id == job_id,
            live(PrintJob),
            live(Model),
            live(File),
            col(File.model_id) == Model.id,
        )
    ).first()
    if not row:
        raise OperationError("print_job_not_found", kind=ErrorKind.NOT_FOUND)
    job, model = row
    if job.printer_id is not None:
        printer_rbac.require_printer_role(
            session, actor, job.printer_id, PrinterRole.VIEW
        )
    elif not actor.is_superuser:
        raise OperationError("admin_required", kind=ErrorKind.FORBIDDEN)
    rbac.require_model_collection_role(
        session, actor, model.collection_id, CollectionRole.VIEW
    )
    return job


def _attempt_read(row: ProductionAttempt) -> AttemptRead:
    result = AttemptRead.model_validate(row)
    if row.source == ProductionAttemptSource.MANUAL and row.printer_id is None:
        # A manual log can display its start without creating a metering window.
        result.started_at = row.observed_started_at
    return result


def attempts(
    session: Session, actor: User, job_id: int, cursor: int, limit: int
) -> AttemptPage:
    job = _require_job(session, actor, job_id)
    rows = session.exec(
        select(ProductionAttempt)
        .where(
            ProductionAttempt.job_id == job_id,
            ProductionAttempt.model_id == job.model_id,
            (col(ProductionAttempt.printer_id) == job.printer_id)
            if not actor.is_superuser
            else True,
            col(ProductionAttempt.id) > cursor,
        )
        .order_by(col(ProductionAttempt.id))
        .limit(limit + 1)
    ).all()
    return AttemptPage(
        items=[_attempt_read(row) for row in rows[:limit]],
        next_cursor=rows[limit - 1].id if len(rows) > limit else None,
    )


def execution(
    session: Session, attempt_id: int, actor: User | None = None, *, lock: bool = False
) -> ProductionAttempt:
    row = session.get(
        ProductionAttempt, attempt_id, with_for_update=lock, populate_existing=lock
    )
    if row is None:
        raise OperationError("attempt_not_found", kind=ErrorKind.NOT_FOUND)
    if actor is not None:
        if row.job_id is None:
            raise OperationError("attempt_not_found", kind=ErrorKind.NOT_FOUND)
        job = _require_job(session, actor, row.job_id)
        if row.model_id != job.model_id or row.file_id != job.file_id:
            raise OperationError("attempt_not_found", kind=ErrorKind.NOT_FOUND)
        if row.printer_id != job.printer_id:
            if row.printer_id is not None:
                printer_rbac.require_printer_role(
                    session, actor, row.printer_id, PrinterRole.VIEW
                )
            elif not actor.is_superuser:
                raise OperationError("admin_required", kind=ErrorKind.FORBIDDEN)
    return row


def latest(session: Session, attempt_id: int) -> ReceiptRead | None:
    row = session.exec(
        select(AttemptReceipt)
        .where(AttemptReceipt.attempt_id == attempt_id)
        .order_by(col(AttemptReceipt.version).desc())
        .limit(1)
    ).first()
    return ReceiptRead.model_validate(row.snapshot) if row else None


def _provider_fields(attempt: ProductionAttempt) -> list[ProviderField]:
    # Unknown semantics can represent a lifetime meter. Only expose explicit
    # per-job deltas, and bind a choice to its value as well as its identity.
    options = []
    for field in attempt.energy_fields:
        if not field.get("per_job"):
            continue
        amount = Decimal(str(field["energy_kwh"])) * 1_000_000
        if not amount.is_finite() or not 0 <= amount <= 2**63 - 1:
            continue
        options.append(
            ProviderField(
                key=_digest(field),
                provider=field["provider"],
                name=field["name"],
                unit=field["unit"],
                energy_mwh=int(amount.to_integral_value(rounding=ROUND_HALF_UP)),
            )
        )
    return options


def _value(
    attempt: ProductionAttempt,
    energy: EnergySummary,
    prior: ReceiptRead | None,
    payload: ReceiptInput | None = None,
) -> ReceiptRead:
    assert attempt.id is not None
    base = prior.manual if prior else ManualAmounts()
    manual = (
        base.model_copy(update=payload.manual.model_dump(exclude_none=True))
        if payload and payload.manual
        else base
    )
    lines = (
        payload.lines
        if payload and payload.lines is not None
        else (prior.lines if prior else [])
    )
    fields = _provider_fields(attempt)
    override = None
    chosen = None
    if payload and payload.energy_field:
        chosen = next((f for f in fields if f.key == payload.energy_field), None)
        if chosen is None:
            raise _conflict("energy_field_changed")
        override = chosen.energy_mwh
    elif payload and payload.energy_kwh is not None:
        override = int(payload.energy_kwh * 1_000_000)
    if override is not None:
        # A total without temporal evidence cannot inherit the original
        # calendar charge. Retain the original for future corrections.
        details = dict(energy.evidence)
        details.pop("selected_field", None)
        details.setdefault(
            "original", energy.model_dump(mode="json", exclude={"evidence"})
        )
        if chosen:
            details["selected_field"] = chosen.model_dump(mode="json")
        energy = energy.model_copy(
            update={
                "energy_mwh": override,
                "source": Source.PROVIDER if chosen else Source.MANUAL,
                "estimated": False,
                "requires_review": False,
                "tariff_amount": None,
                "evidence": details,
            }
        )
    elif (
        len(attempt.energy_fields) > 1
        and fields
        and energy.source != Source.MANUAL
        and "selected_field" not in energy.evidence
    ):
        energy = energy.model_copy(update={"requires_review": True})
    charge = compose_attempt(
        attempt,
        energy.energy_mwh,
        energy_estimated=energy.estimated,
        lines=lines,
        manual=manual,
        scheduled=energy.tariff_version is not None,
        scheduled_amount=energy.tariff_amount,
    )
    if energy.tariff_currency and energy.tariff_currency != charge.currency:
        raise _conflict("currency_mismatch")
    total = (
        format(Money(charge.currency, charge.total_micros).decimal, "f")
        if charge.currency and charge.total_micros is not None
        else None
    )
    missing = list(charge.missing)
    # Keep private slicer evidence out of both the physical view and exports.
    # A priced component (including an explicit zero) needs no further input.
    if (
        attempt.material_extraction_state == MaterialExtractionState.REVIEW
        and charge.breakdown.get("material") is None
        and manual.material is None
    ):
        reason = (attempt.gcode_material_evidence or {}).get("review_reason")
        if reason == "revision_unavailable":
            missing.append("material_source_unavailable")
        elif reason in ("revision_changed", "revision_or_plate_changed"):
            missing.append("material_source_changed")
        else:
            missing.append("material_review")
    if energy.requires_review:
        missing.append("energy_review")
    if attempt.state not in {
        PrintJobState.FAILED,
        PrintJobState.CANCELLED,
        PrintJobState.COMPLETED,
    }:
        missing.append("outcome")
    result = ReceiptRead(
        attempt_id=attempt.id,
        version=prior.version if prior else 0,
        state=ReceiptState.PROVISIONAL,
        currency=charge.currency,
        total=total,
        estimated=charge.estimated,
        missing=missing,
        breakdown=charge.breakdown,
        energy=energy,
        energy_fields=fields,
        manual=manual,
        lines=lines,
        preview_hash="",
    )
    result.preview_hash = _digest(result.model_dump(mode="json"))
    return result


def preview(
    session: Session, attempt: ProductionAttempt, *, refresh: bool = False
) -> ReceiptRead:
    assert attempt.id is not None
    prior = latest(session, attempt.id)
    if prior and not refresh:
        return prior
    from app.modules.printing.energy.evidence import summarize

    energy = (
        prior.energy
        if prior
        and (
            prior.energy.source == Source.MANUAL
            or "selected_field" in prior.energy.evidence
        )
        else summarize(session, attempt)
    )
    return _value(attempt, energy, prior)


def recorded(session: Session, attempt_id: int, actor: User) -> ReceiptRead:
    """The cost of an attempt for an administrator.

    A saved receipt outlives its print job, because reports and lots keep
    referring to it. It can be read then, but no longer corrected.
    """
    try:
        return preview(session, execution(session, attempt_id, actor))
    except OperationError as error:
        if error.kind is not ErrorKind.NOT_FOUND:
            raise
        saved = latest(session, attempt_id)
        if saved is None:
            raise
        return saved


def energy_read(session: Session, attempt: ProductionAttempt) -> EnergyRead:
    from app.modules.printing.energy.evidence import summarize

    saved = session.exec(
        select(AttemptSettlement.public_energy).where(
            AttemptSettlement.attempt_id == attempt.id
        )
    ).first()
    if saved is not None:
        return EnergyRead.model_validate(saved)
    return EnergyRead.model_validate(summarize(session, attempt), from_attributes=True)


def proposal(session: Session, attempt_id: int) -> ReceiptRead | None:
    raw = session.exec(
        select(AttemptSettlement.proposal).where(
            AttemptSettlement.attempt_id == attempt_id
        )
    ).first()
    return ReceiptRead.model_validate(raw) if raw else None


def charge_for(session: Session, attempt_id: int) -> AttemptCharge:
    receipt = preview(session, execution(session, attempt_id))
    amount = (
        Money.from_decimal(receipt.currency, Decimal(receipt.total))
        if receipt.currency and receipt.total is not None
        else None
    )
    missing = tuple(receipt.missing)
    if receipt.state == ReceiptState.INCOMPLETE:
        missing += ("archived",)
    return AttemptCharge(
        attempt_id,
        receipt.version,
        receipt.currency,
        amount.micros if amount and not missing else None,
        receipt.estimated,
        missing,
        receipt.breakdown
        | {
            "receipt_id": receipt.receipt_id,
            "preview_hash": receipt.preview_hash,
            "energy": receipt.energy.model_dump(mode="json"),
        },
    )


def persist(
    session: Session,
    result: ReceiptRead,
    prior: ReceiptRead | None,
    *,
    actor_id: int | None,
    key: str,
    digest: str,
    reason: str | None,
) -> ReceiptRead:
    result.version = (prior.version if prior else 0) + 1
    result.previous_id = prior.receipt_id if prior else None
    result.created_at = utcnow()
    result.reason = reason
    total = (
        Money.from_decimal(result.currency, Decimal(result.total))
        if result.currency and result.total is not None
        else None
    )
    row = AttemptReceipt(
        attempt_id=result.attempt_id,
        version=result.version,
        previous_id=result.previous_id,
        state=result.state,
        command_key=key,
        command_hash=digest,
        currency=result.currency,
        total_micros=total.micros if total else None,
        energy_mwh=result.energy.energy_mwh,
        actor_id=actor_id,
        reason=reason,
        created_at=result.created_at,
        snapshot={},
    )
    session.add(row)
    session.flush()
    result.receipt_id = row.id
    row.snapshot = result.model_dump(mode="json")
    # Keep the physical summary available after sample retention without
    # deserializing financial history for a viewer.
    work = session.get(AttemptSettlement, result.attempt_id)
    if work is None:
        work = AttemptSettlement(attempt_id=result.attempt_id)
        session.add(work)
    work.public_energy = EnergyRead.model_validate(
        result.energy, from_attributes=True
    ).model_dump(mode="json")
    work.proposal = None
    record_cost_changes(session, AnalyticsFactKind.COST_ATTEMPT, [result.attempt_id])
    return result


def write(
    session: Session,
    actor: User,
    attempt_id: int,
    payload: ReceiptInput,
    key: str,
    *,
    correction: int | None = None,
) -> ReceiptRead:
    begin_write(session, immediate=True)
    actor_id = session.exec(
        select(col(User.id))
        .where(
            User.id == actor.id,
            User.auth_version == actor.auth_version,
            User.is_superuser,
            User.is_active,
            live(User),
        )
        .with_for_update()
    ).first()
    if actor_id is None:
        raise OperationError("admin_required", kind=ErrorKind.FORBIDDEN)
    # Financial commands always lock the actor before any physical attempt.
    attempt = execution(session, attempt_id, actor, lock=True)
    digest = _digest([correction, payload.model_dump(mode="json")])
    previous = session.exec(
        select(AttemptReceipt).where(
            AttemptReceipt.actor_id == actor_id,
            AttemptReceipt.attempt_id == attempt_id,
            AttemptReceipt.command_key == key,
        )
    ).first()
    if previous:
        if digest != previous.command_hash:
            raise _conflict("idempotency_key_conflict")
        return ReceiptRead.model_validate(previous.snapshot)
    current = preview(session, attempt)
    if (
        current.version != payload.version
        or current.preview_hash != payload.preview_hash
    ):
        raise _conflict("attempt_cost_changed")
    if correction is not None:
        if correction != current.receipt_id or not (payload.reason or "").strip():
            raise _conflict("correction_requires_current_receipt")
    elif current.state != ReceiptState.PROVISIONAL:
        raise _conflict("closed_receipt_requires_correction")
    reviewed = current
    if payload.proposal_hash:
        change = proposal(session, attempt_id)
        if (
            change is None
            or change.version != current.version
            or change.preview_hash != payload.proposal_hash
        ):
            raise _conflict("proposal_changed")
        reviewed = change
    result = _value(attempt, reviewed.energy, current, payload)
    if (
        payload.proposal_hash
        and _value(attempt, reviewed.energy, current).preview_hash
        != payload.proposal_hash
    ):
        raise _conflict("proposal_changed")
    if payload.close:
        if result.missing or result.total is None:
            raise _conflict("attempt_cost_incomplete")
        if result.estimated and not payload.accept_estimates:
            raise _conflict("accept_estimates_required")
        result.state = ReceiptState.CLOSED
    elif payload.archive:
        result.state = ReceiptState.INCOMPLETE
    if current.state == ReceiptState.CLOSED and result.state != ReceiptState.CLOSED:
        raise _conflict("closed_receipt_requires_replacement")
    result = persist(
        session,
        result,
        current,
        actor_id=actor_id,
        key=key,
        digest=digest,
        reason=payload.reason,
    )
    session.commit()
    return result


def receipt_attempt(session: Session, receipt_id: int) -> int:
    row = session.get(AttemptReceipt, receipt_id)
    if row is None:
        raise OperationError("receipt_not_found", kind=ErrorKind.NOT_FOUND)
    return row.attempt_id


def history(
    session: Session, receipt_id: int, cursor: int | None, limit: int
) -> ReceiptPage:
    attempt_id = receipt_attempt(session, receipt_id)
    query = select(AttemptReceipt).where(AttemptReceipt.attempt_id == attempt_id)
    if cursor is not None:
        query = query.where(col(AttemptReceipt.id) < cursor)
    rows = session.exec(
        query.order_by(col(AttemptReceipt.id).desc()).limit(limit + 1)
    ).all()
    return ReceiptPage(
        items=[ReceiptRead.model_validate(row.snapshot) for row in rows[:limit]],
        next_cursor=rows[limit - 1].id if len(rows) > limit else None,
    )
