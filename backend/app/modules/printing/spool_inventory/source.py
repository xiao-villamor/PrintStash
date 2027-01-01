"""Which inventory an installation uses. It is never both at once.

``system_config`` holds the choice and its row lock orders a first local roll
against a Spoolman connection being saved at the same time.
"""

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import Printer, PrinterMaterialSlot, SystemConfig
from app.db.scopes import live
from app.modules.administration import config_repository
from app.modules.printing import spoolman_editing
from app.schemas.editing import EditingBase
from app.schemas.spool_inventory import InventorySource
from app.schemas.spoolman_snapshot import FeedComparison, SpoolmanSnapshot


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


def compare_feeds(
    session: Session, snapshot: SpoolmanSnapshot
) -> list[FeedComparison] | None:
    """Compare only external references. A local roll can reuse the same numeric ID."""
    if selected(session.get(SystemConfig, 1)) != InventorySource.SPOOLMAN:
        return None
    rolls = {row.id: row for row in snapshot.root}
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
        row = rolls.get(spool_id)
        comparison = FeedComparison(
            printer=printer, slot=label, spool_id=spool_id, status="unverified"
        )
        if row is None:
            comparison.status = "missing"
        elif row.archived:
            comparison.status = "archived"
        elif filament_id is not None and row.filament.id is not None:
            comparison.status = (
                "matched" if row.filament.id == filament_id else "mismatch"
            )
        comparisons.append(comparison)
    return comparisons
