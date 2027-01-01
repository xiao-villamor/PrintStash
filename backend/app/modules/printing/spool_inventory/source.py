"""Which inventory an installation uses. It is never both at once.

``system_config`` holds the choice and its row lock orders a first local roll
against a Spoolman connection being saved at the same time.
"""

from sqlalchemy import and_
from sqlalchemy import select as sa_select
from sqlalchemy.orm import Session as OrmSession
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    Printer,
    PrinterMaterialSlot,
    PrintJob,
    PrintJobSpool,
    PrintSpoolRole,
    SystemConfig,
)
from app.db.models.printing import ACTIVE_PRINT_STATE_PREDICATE
from app.db.scopes import live
from app.modules.administration import config_repository
from app.modules.printing import spoolman_editing
from app.schemas.editing import EditingBase
from app.schemas.spool_inventory import InventorySource
from app.schemas.spoolman_snapshot import (
    FeedComparison,
    PrintComparison,
    ReferenceStatus,
    SnapshotRow,
    SpoolmanSnapshot,
)


def selected(config: SystemConfig | None) -> InventorySource:
    """A Spoolman address counts while switched off: its owner still uses it."""
    if config is None:
        return InventorySource.UNCONFIGURED
    if config.local_inventory_enabled:
        return InventorySource.LOCAL
    if config.spoolman_enabled or config.spoolman_base_url is not None:
        return InventorySource.SPOOLMAN
    return InventorySource.UNCONFIGURED


def stock_target(edit: EditingBase, config: SystemConfig | None) -> str | None:
    if config is None:
        return None
    if config.local_inventory_enabled:
        return f"local-target-e{edit.edit_epoch}"
    if config.spoolman_enabled:
        return spoolman_editing.inventory_target(edit, config)
    return None


def is_local_target(target: str) -> bool:
    return target.startswith("local-target-e")


def lock(session: Session) -> SystemConfig:
    """Serialize inventory writes and source changes until the caller commits."""
    config_repository.get_or_create(session, commit=False)
    session.flush()
    return session.get_one(
        SystemConfig, 1, with_for_update=True, populate_existing=True
    )


def activate_local(config: SystemConfig) -> None:
    if selected(config) is InventorySource.SPOOLMAN:
        raise OperationError("spoolman_inventory_active", kind=ErrorKind.CONFLICT)
    config.local_inventory_enabled = True


def refuse_while_local(config: SystemConfig) -> None:
    """Spoolman cannot be connected over rolls PrintStash already keeps."""
    if selected(config) is InventorySource.LOCAL:
        raise OperationError("local_inventory_active", kind=ErrorKind.CONFLICT)


def _compare(row: SnapshotRow | None, filament_id: int | None) -> ReferenceStatus:
    if row is None:
        return "missing"
    if row.archived:
        return "archived"
    if filament_id is None or row.filament.id is None:
        return "unverified"
    return "matched" if row.filament.id == filament_id else "mismatch"


def compare_references(
    session: Session, snapshot: SpoolmanSnapshot
) -> tuple[list[FeedComparison], list[PrintComparison]] | tuple[None, None]:
    """Compare only external references. A local roll can reuse the same numeric ID."""
    edit, config = spoolman_editing.read(session)
    if selected(config) != InventorySource.SPOOLMAN:
        return None, None
    rolls = {row.id: row for row in snapshot.root}
    return _feeds(session, rolls), _prints(
        session, rolls, spoolman_editing.inventory_target(edit, config)
    )


def _feeds(session: Session, rolls: dict[int, SnapshotRow]) -> list[FeedComparison]:
    slot = PrinterMaterialSlot
    statement = (
        select(Printer.name, slot.label, slot.spool_id, slot.spool_filament_id)
        .select_from(slot)
        .join(Printer, col(Printer.id) == col(slot.printer_id))
        .where(live(Printer), col(slot.spool_id).is_not(None))
        .order_by(col(Printer.name), col(Printer.id), col(slot.label), col(slot.id))
    )
    comparisons = []
    for printer, label, spool_id, filament_id in session.exec(statement):
        assert spool_id is not None
        comparisons.append(
            FeedComparison(
                printer=printer,
                slot=label,
                spool_id=spool_id,
                status=_compare(rolls.get(spool_id), filament_id),
            )
        )
    return comparisons


def _prints(
    session: OrmSession, rolls: dict[int, SnapshotRow], current: str | None
) -> list[PrintComparison]:
    """A tool plan supersedes the whole-job projection. Reports never identify a plan."""
    plan = PrintJobSpool
    statement = (
        sa_select(
            col(PrintJob.id),
            col(PrintJob.spool_selection_target),
            col(PrintJob.spool_id),
            col(PrintJob.spool_filament_id),
            col(plan.tool_index),
            col(plan.spool_id),
            col(plan.spool_filament_id),
        )
        .select_from(PrintJob)
        .outerjoin(
            plan,
            and_(
                col(plan.print_job_id) == col(PrintJob.id),
                col(plan.role) == PrintSpoolRole.PLANNED,
            ),
        )
        .where(live(PrintJob), ACTIVE_PRINT_STATE_PREDICATE)
        .order_by(col(PrintJob.id), col(plan.tool_index), col(plan.id))
    )
    result = []
    for (
        job_id,
        target,
        legacy_id,
        legacy_filament,
        tool,
        spool_id,
        filament_id,
    ) in session.execute(statement):
        if spool_id is None:
            spool_id, filament_id = legacy_id, legacy_filament
        if spool_id is None:
            continue
        assert job_id is not None
        status = _compare(rolls.get(spool_id), filament_id)
        if target is None and status == "matched":
            status = "unverified"
        result.append(
            PrintComparison(
                job_id=job_id,
                tool_index=tool,
                spool_id=spool_id,
                status="other_inventory"
                if target is not None and target != current
                else status,
            )
        )
    return result
