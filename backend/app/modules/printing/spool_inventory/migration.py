"""A confirmed switch from external stock to locally opened rolls."""

from dataclasses import dataclass
from datetime import timedelta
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
    StockReason,
    SystemConfig,
    User,
)
from app.db.models.printing import ACTIVE_PRINT_STATE_PREDICATE
from app.db.models.spool_consumption import SpoolConsumptionState
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.printing import print_spools, spoolman_editing
from app.modules.printing.spool_inventory import source
from app.modules.printing.spool_reservations.allocation import (
    QueuedPlan,
    attempt_rows,
    queue_plans,
)
from app.modules.printing.spool_reservations.inventory import (
    normalize_color,
    normalize_material,
)
from app.schemas.spoolman_snapshot import SnapshotRow, SpoolmanSnapshot


def lock_assignments(session: Session) -> None:
    session.exec(select(Printer.id).order_by(col(Printer.id)).with_for_update()).all()

    session.exec(
        select(PrintJob.id)
        .where(live(PrintJob), ACTIVE_PRINT_STATE_PREDICATE)
        .order_by(col(PrintJob.id))
        .with_for_update()
    ).all()


@dataclass(frozen=True)
class SwitchPlan:
    token: str
    queue: list[QueuedPlan]


def _verified(plan: QueuedPlan, rolls: dict[int, SnapshotRow]) -> bool:
    job = plan.job
    if (
        job.dispatch_claimed_at is not None
        or job.start_requested_at is not None
        or job.dispatch_attempts
        or not plan.candidate.plan
        or plan.stored is None
    ):
        return False
    for entry in plan.candidate.plan:
        key = entry.spool.spool_id
        row = rolls.get(key)
        if (
            row is None
            or row.archived
            or row.filament.id is None
            or row.filament.id != entry.spool.spool_filament_id
        ):
            return False
        if plan.stored.identities.get(str(key)) != [
            row.filament.id,
            normalize_material(row.filament.material),
            normalize_color(row.filament.color_hex),
        ]:
            return False
    return True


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
    plan = _review(session, snapshot)
    return plan.token if plan else None


def _review(session: Session, snapshot: SpoolmanSnapshot) -> SwitchPlan | None:
    edit, config = spoolman_editing.read(session)
    target = spoolman_editing.inventory_target(edit, config)
    if not target or session.exec(select(LocalSpool.id).limit(1)).first() is not None:
        return None
    queue = queue_plans(session, target)
    active = session.exec(
        select(PrintJob.id).where(live(PrintJob), ACTIVE_PRINT_STATE_PREDICATE)
    ).all()
    if set(active) != {item.job.id for item in queue}:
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
    for item in queue:
        if not _verified(item, rolls):
            return None
        digest.update(repr((item.candidate, item.job.updated_at)).encode())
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
    return SwitchPlan(digest.hexdigest(), queue)


def disconnect(
    session: Session,
    actor: User,
    config: SystemConfig,
    snapshot: SpoolmanSnapshot,
    token: str,
) -> SwitchPlan:
    plan = _review(session, snapshot)
    if plan is None or plan.token != token:
        raise OperationError("inventory_preview_changed", kind=ErrorKind.CONFLICT)
    edit, _ = spoolman_editing.read(session)
    spoolman_editing.claim(session, actor, config, edit)
    config.spoolman_enabled = False
    config.spoolman_write_enabled = False
    config.spoolman_write_force = False
    config.spoolman_base_url = None
    config.spoolman_api_key = None
    config.updated_at = utcnow()
    return plan


def transfer(
    session: Session, actor: User, opened: dict[int, LocalSpool], plan: SwitchPlan
) -> None:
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

    if plan.queue:
        session.flush()
        target = source.stock_target(*spoolman_editing.read(session))
        assert target and source.is_local_target(target)
        for queued in plan.queue:
            _transfer_job(session, actor, opened, queued, target)


def _transfer_job(
    session: Session,
    actor: User,
    opened: dict[int, LocalSpool],
    queued: QueuedPlan,
    target: str,
) -> None:
    job = queued.job
    stored = queued.stored
    assert stored is not None
    local = []
    identities: dict[str, list[int | str | None]] = {}
    for entry in queued.candidate.plan:
        roll = opened[entry.spool.spool_id]
        key = stored_id(roll)
        local.append(
            print_spools.PlannedSpool(
                entry.tool_index, print_spools.SpoolSnapshot(key, roll.name, None)
            )
        )
        identities[str(key)] = [
            None,
            normalize_material(roll.material),
            normalize_color(roll.color_hex),
        ]
    print_spools.replace_plan(
        session, job, local, selection_target=print_spools.VerifiedSpoolTarget(target)
    )
    stored.identities = identities
    stored.hold_reason = StockReason.REVIEW_REQUIRED
    stored.compatibility_confirmation = None
    job.updated_at = max(
        utcnow().replace(tzinfo=None),
        job.updated_at.replace(tzinfo=None) + timedelta(microseconds=1),
    )
    job.updated_by = stored_id(actor)
    session.add(stored)
    session.add(job)
