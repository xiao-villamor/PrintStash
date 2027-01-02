"""A confirmed switch from external stock to locally opened rolls."""

from hashlib import sha256

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import (
    LocalSpool,
    MaterialSource,
    Printer,
    PrinterMaterialSlot,
    PrintJob,
    SpoolConsumptionReceipt,
    SystemConfig,
    User,
)
from app.db.models.printing import ACTIVE_PRINT_STATE_PREDICATE
from app.db.models.spool_consumption import SpoolConsumptionState
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.printing import spoolman_editing
from app.modules.printing.spool_reservations.allocation import attempt_rows
from app.schemas.spoolman_snapshot import SpoolmanSnapshot


def lock_printers(session: Session) -> None:
    session.exec(select(Printer.id).order_by(col(Printer.id)).with_for_update()).all()


def _assignments(session: Session):
    return session.exec(
        select(PrinterMaterialSlot, Printer)
        .join(Printer, col(Printer.id) == col(PrinterMaterialSlot.printer_id))
        .where(
            col(PrinterMaterialSlot.spool_id).is_not(None),
            col(PrinterMaterialSlot.source).in_(
                [MaterialSource.MANUAL, MaterialSource.BAMBU_AMS]
            ),
        )
        .order_by(col(PrinterMaterialSlot.id))
        .execution_options(populate_existing=True)
    ).all()


def preview_token(session: Session, snapshot: SpoolmanSnapshot) -> str | None:
    edit, config = spoolman_editing.read(session)
    target = spoolman_editing.inventory_target(edit, config)
    if not target or session.exec(select(LocalSpool.id).limit(1)).first() is not None:
        return None
    if (
        session.exec(
            select(PrintJob.id)
            .where(live(PrintJob), ACTIVE_PRINT_STATE_PREDICATE)
            .limit(1)
        ).first()
        is not None
    ):
        return None
    if (
        attempt_rows(session, target)
        or session.exec(
            select(SpoolConsumptionReceipt.id)
            .where(
                col(SpoolConsumptionReceipt.state).in_(
                    [
                        SpoolConsumptionState.OBSERVING,
                        SpoolConsumptionState.NEEDS_REVIEW,
                    ]
                )
            )
            .limit(1)
        ).first()
        is not None
    ):
        return None
    rolls = {row.id: row for row in snapshot.root}
    digest = sha256(snapshot.model_dump_json().encode())
    digest.update(spoolman_editing.etag(edit).encode())
    digest.update(target.encode())
    for slot, printer in _assignments(session):
        assert slot.spool_id is not None
        row = rolls.get(slot.spool_id)
        if (
            slot.source != MaterialSource.MANUAL
            or printer.deleted_at is not None
            or row is None
            or row.archived
            or row.filament.id is None
            or row.filament.id != slot.spool_filament_id
        ):
            return None
        digest.update(
            repr(
                (
                    printer.id,
                    printer.name,
                    slot.id,
                    slot.slot_key,
                    slot.label,
                    slot.spool_id,
                    slot.updated_at,
                )
            ).encode()
        )
    return digest.hexdigest()


def disconnect(
    session: Session,
    actor: User,
    config: SystemConfig,
    snapshot: SpoolmanSnapshot,
    token: str,
) -> None:
    if token != preview_token(session, snapshot):
        raise OperationError("inventory_preview_changed", kind=ErrorKind.CONFLICT)
    edit, _ = spoolman_editing.read(session)
    spoolman_editing.claim(session, actor, config, edit)
    config.spoolman_enabled = False
    config.spoolman_write_enabled = False
    config.spoolman_write_force = False
    config.spoolman_base_url = None
    config.spoolman_api_key = None
    config.updated_at = utcnow()


def transfer(session: Session, actor: User, opened: dict[int, LocalSpool]) -> None:
    now = utcnow()
    for slot, printer in _assignments(session):
        assert slot.spool_id is not None
        roll = opened[slot.spool_id]
        slot.spool_id = stored_id(roll)
        slot.spool_name = roll.name
        slot.spool_filament_id = None
        slot.updated_at = printer.updated_at = now
        slot.updated_by = stored_id(actor)
        session.add(slot)
        session.add(printer)
