"""Which inventory an installation uses. It is never both at once.

``system_config`` holds the choice and its row lock orders a first local roll
against a Spoolman connection being saved at the same time.
"""

from sqlmodel import Session

from app.core.errors import ErrorKind, OperationError
from app.db.models import SystemConfig
from app.modules.administration import config_repository
from app.modules.printing import spoolman_editing
from app.schemas.editing import EditingBase
from app.schemas.spool_inventory import InventorySource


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
