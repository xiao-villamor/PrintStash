"""Bounded administrative reads and conditional receipt reconciliation."""

from __future__ import annotations

import base64
from binascii import Error as Base64Error
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, NaiveDatetime, ValidationError
from sqlalchemy import and_, or_
from sqlmodel import Session, col, select

from app.core.conditional_edits import parse_if_match
from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import JobKind, User
from app.db.models.spool_consumption import (
    SpoolConsumptionReason as Reason,
)
from app.db.models.spool_consumption import (
    SpoolConsumptionReceipt,
    SpoolConsumptionResolution,
)
from app.db.models.spool_consumption import (
    SpoolConsumptionState as State,
)
from app.db.transactions import begin_write
from app.modules.printing import (
    print_spools,
    spool_reservations,
    spoolman_editing,
)
from app.modules.work.submission import nudge_after_commit
from app.schemas.editing import EditingBase, EditPrecondition
from app.schemas.spool_consumption import SpoolConsumptionPage, SpoolConsumptionRead

type ReceiptFilter = Literal["needs_review", "all"]


class _Cursor(BaseModel):
    status: ReceiptFilter
    printer: int | None
    time: NaiveDatetime
    id: int


def require_current_admin(
    session: Session, actor_id: int, auth_version: int, *, lock: bool = False
) -> None:
    statement = select(
        col(User.is_active),
        col(User.is_superuser),
        col(User.auth_version),
        col(User.deleted_at),
    ).where(col(User.id) == actor_id)
    # This read must fence authority changes and remain compatible with FK checks.
    row = session.execute(
        statement.with_for_update(read=True) if lock else statement
    ).one_or_none()
    if (
        row is None
        or not row.is_active
        or not row.is_superuser
        or row.auth_version != auth_version
        or row.deleted_at is not None
    ):
        raise OperationError("admin_required", kind=ErrorKind.FORBIDDEN)


def receipt_etag(receipt: SpoolConsumptionRead) -> str:
    return f'"{_aggregate(receipt.id)}-e{receipt.edit_epoch}-v{receipt.edit_version}"'


def _aggregate(receipt_id: int) -> str:
    return f"spoolman-consumption-{receipt_id}"


def _can_reconcile(receipt: SpoolConsumptionReceipt, now: datetime) -> bool:
    return receipt.state is State.NEEDS_REVIEW and (
        receipt.flight_until is None
        or ensure_utc(now) >= ensure_utc(receipt.flight_until)
    )


def _read(
    receipt: SpoolConsumptionReceipt,
    edit: EditingBase,
    now: datetime,
    target: str | None,
) -> SpoolConsumptionRead:
    assert (
        receipt.id is not None
        and receipt.grams is not None
        and receipt.finished_at is not None
    )
    assert receipt.state is not State.OBSERVING
    effect: Literal["none", "possible", "confirmed", "native_tracking"] = "none"
    if receipt.state is State.APPLIED:
        effect = "confirmed"
    elif receipt.dispatch_started_at is not None:
        effect = "possible"
    elif receipt.reason in (
        Reason.NATIVE_ACTIVE,
        Reason.NATIVE_PENDING,
        Reason.NATIVE_TARGET_UNVERIFIED,
    ):
        effect = "native_tracking"
    return SpoolConsumptionRead(
        id=receipt.id,
        print_job_id=receipt.print_job_id,
        printer_id=receipt.printer_id,
        printer_name=receipt.printer_name,
        spool_id=receipt.spool_id,
        feed_key=receipt.feed_key,
        grams=receipt.grams,
        basis=receipt.basis,
        state=receipt.state.value,
        reason=receipt.reason,
        effect=effect,
        finished_at=ensure_utc(receipt.finished_at),
        observed_at=ensure_utc(receipt.observed_at) if receipt.observed_at else None,
        target_matches_current=target is not None
        and receipt.spool_selection_target == target,
        can_reconcile=_can_reconcile(receipt, now),
        resolution=receipt.resolution,
        resolved_at=ensure_utc(receipt.resolved_at) if receipt.resolved_at else None,
        edit_epoch=edit.edit_epoch,
        edit_version=receipt.edit_version,
    )


def _lookup(
    session: Session, receipt_id: int, *, lock: bool = False
) -> SpoolConsumptionReceipt:
    statement = select(SpoolConsumptionReceipt).where(
        col(SpoolConsumptionReceipt.id) == receipt_id,
        col(SpoolConsumptionReceipt.state) != State.OBSERVING,
    )
    receipt = session.exec(
        statement.with_for_update() if lock else statement
    ).one_or_none()
    if receipt is None:
        raise OperationError("spoolman_receipt_not_found", kind=ErrorKind.NOT_FOUND)
    return receipt


def read_receipt(session: Session, receipt_id: int) -> SpoolConsumptionRead:
    edit, config = spoolman_editing.read(session)
    return _read(
        _lookup(session, receipt_id),
        edit,
        utcnow(),
        spoolman_editing.inventory_target(edit, config),
    )


def read_page(
    session: Session,
    *,
    status: ReceiptFilter,
    printer_id: int | None,
    limit: int,
    cursor: str | None,
) -> SpoolConsumptionPage:
    state = col(SpoolConsumptionReceipt.state)
    time = col(SpoolConsumptionReceipt.finished_at)
    row_id = col(SpoolConsumptionReceipt.id)
    statement = select(SpoolConsumptionReceipt).where(
        state == State.NEEDS_REVIEW if status == "needs_review" else time.is_not(None)
    )
    if printer_id is not None:
        statement = statement.where(
            col(SpoolConsumptionReceipt.printer_id) == printer_id
        )
    if cursor is not None:
        try:
            position = _Cursor.model_validate_json(
                base64.b64decode(cursor, altchars=b"-_", validate=True)
            )
        except ValueError, Base64Error, ValidationError:
            raise OperationError(
                "spoolman_receipt_cursor_invalid", kind=ErrorKind.UNPROCESSABLE
            ) from None
        if (
            position.status != status
            or position.printer != printer_id
            or position.id < 1
        ):
            raise OperationError(
                "spoolman_receipt_cursor_invalid", kind=ErrorKind.UNPROCESSABLE
            )
        statement = statement.where(
            or_(time < position.time, and_(time == position.time, row_id < position.id))
        )
    records = session.exec(
        statement.order_by(time.desc(), row_id.desc()).limit(limit + 1)
    ).all()
    edit, config = spoolman_editing.read(session)
    now = utcnow()
    target = spoolman_editing.inventory_target(edit, config)
    items = [_read(row, edit, now, target) for row in records[:limit]]
    next_cursor = None
    if len(records) > limit:
        last = records[limit - 1]
        assert last.id is not None and last.finished_at is not None
        placement = _Cursor(
            status=status, printer=printer_id, time=last.finished_at, id=last.id
        )
        next_cursor = base64.urlsafe_b64encode(
            placement.model_dump_json().encode()
        ).decode()
    return SpoolConsumptionPage(items=items, next_cursor=next_cursor)


def _lock_receipt(
    session: Session, actor: User, receipt_id: int, precondition: EditPrecondition
) -> SpoolConsumptionReceipt:
    """Lock a receipt for one edit, after its inventory and its editor.

    Stock review takes the locks in this order too.
    """
    base = parse_if_match(_aggregate(receipt_id), precondition)
    if base is None:
        raise OperationError(
            "edit_precondition_required", kind=ErrorKind.PRECONDITION_REQUIRED
        )
    assert actor.id is not None
    begin_write(session, immediate=True)
    target = session.exec(
        select(col(SpoolConsumptionReceipt.spool_selection_target)).where(
            col(SpoolConsumptionReceipt.id) == receipt_id
        )
    ).one_or_none()
    if target is not None:
        spool_reservations.lock_stock(session)
    require_current_admin(session, actor.id, actor.auth_version, lock=True)
    receipt = _lookup(session, receipt_id, lock=True)
    edit, _ = spoolman_editing.read(session)
    if base.edit_epoch != edit.edit_epoch or base.edit_version != receipt.edit_version:
        raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
    return receipt


def choose_spool(
    session: Session,
    actor: User,
    receipt_id: int,
    precondition: EditPrecondition,
    spool_id: int,
    selection_target: str,
) -> SpoolConsumptionRead:
    """Say which spool was in the tray, and let it be charged."""
    receipt = _lock_receipt(session, actor, receipt_id, precondition)
    if (
        receipt.reason is not Reason.SPOOL_NOT_CHOSEN
        or receipt.state is not State.NEEDS_REVIEW
    ):
        raise OperationError("spoolman_receipt_spool_known", kind=ErrorKind.CONFLICT)
    if print_spools.verify_selection_target(session, actor, selection_target) is None:
        raise OperationError("spool_selection_unverified", kind=ErrorKind.FORBIDDEN)
    edit, config = spoolman_editing.read(session)
    if config is None or not config.spoolman_write_enabled:
        raise OperationError("spoolman_write_disabled", kind=ErrorKind.CONFLICT)
    receipt.spool_id = spool_id
    receipt.spool_selection_target = selection_target
    receipt.settings_epoch = edit.edit_epoch
    receipt.settings_version = edit.edit_version
    receipt.reason = Reason.INTERRUPTED_BEFORE_DISPATCH
    receipt.edit_version += 1
    nudge_after_commit(session, JobKind.PRINTING_SPOOL_ESTIMATE)
    result = _read(receipt, edit, utcnow(), selection_target)
    session.commit()
    return result


def reconcile(
    session: Session,
    actor: User,
    receipt_id: int,
    precondition: EditPrecondition,
    resolution: SpoolConsumptionResolution,
) -> SpoolConsumptionRead:
    receipt = _lock_receipt(session, actor, receipt_id, precondition)
    target = receipt.spool_selection_target
    edit, config = spoolman_editing.read(session)
    now = utcnow()
    if not _can_reconcile(receipt, now):
        raise OperationError(
            "spoolman_receipt_not_reconcilable", kind=ErrorKind.CONFLICT
        )
    if target is not None and receipt.spool_id is not None:
        spool_reservations.stage_accounting_change(session, target, receipt.spool_id)
    receipt.state = State.RECONCILED
    receipt.resolution = resolution
    receipt.resolved_at = ensure_utc(now).replace(tzinfo=None)
    receipt.resolved_by = actor.id
    receipt.edit_version += 1
    if receipt.production_attempt_id is not None:
        session.flush()
        spool_reservations.settle_estimates(session, receipt.production_attempt_id)
    result = _read(receipt, edit, now, spoolman_editing.inventory_target(edit, config))
    session.commit()
    return result
