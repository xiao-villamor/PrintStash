"""Administrator control over whether assistants can connect, and at which address.

A stored choice overlays ``mcp_public_url`` like every database setting
(ADR-0002); without one ``VAULT_MCP_PUBLIC_URL`` decides. The overlaid value is
the address being served, and it is empty while assistants are turned off.
"""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session, col, select

from app.core.config import override_setting, settings
from app.core.errors import ErrorKind, OperationError
from app.db.models import LibraryRevision, SystemConfig, User
from app.db.transactions import rollback_on_failure
from app.modules.administration import config_edits
from app.modules.derivatives import policy as derivative_policy
from app.schemas.editing import EditingBase

MCP_PATH = "/mcp"
_KEY = "mcp_public_url"


class McpAccessOn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: Literal[True]
    address: str = Field(min_length=1, max_length=500)


class McpAccessOff(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: Literal[False]


McpAccessUpdate = McpAccessOn | McpAccessOff


class McpAccessRead(EditingBase):
    enabled: bool
    address: str | None


def is_mcp_resource(url: str) -> bool:
    """Whether a URL can be the OAuth resource assistants connect to."""
    try:
        parsed = urlsplit(url)
        _ = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and bool(parsed.hostname)
        and parsed.username is None
        and not parsed.query
        and not parsed.fragment
        and parsed.path == MCP_PATH
    )


def mcp_resource(address: str) -> str:
    """The MCP URL of a PrintStash address, with or without its ``/mcp`` path."""
    base = address.strip().rstrip("/").removesuffix(MCP_PATH).rstrip("/")
    scheme, separator, host = base.partition("://")
    host = host.lower().removesuffix(":443")
    resource = f"{scheme.lower()}{separator}{host}{MCP_PATH}"
    if not host.isascii() or not is_mcp_resource(resource):
        raise OperationError("mcp_address_invalid", kind=ErrorKind.UNPROCESSABLE)
    return resource


def apply_mcp_overlay(config: SystemConfig) -> None:
    if config.mcp_enabled is None:
        return
    override_setting(_KEY, _saved_address(config) or "" if config.mcp_enabled else "")


def _saved_address(config: SystemConfig | None) -> str | None:
    stored = None if config is None else config.mcp_public_url
    return stored or settings.frozen.mcp_public_url or None


def read_access(session: Session) -> McpAccessRead:
    config, epoch = session.exec(
        select(SystemConfig, LibraryRevision.epoch)
        .select_from(LibraryRevision)
        .outerjoin(SystemConfig, col(SystemConfig.id) == 1)
        .where(col(LibraryRevision.id) == 1)
        .execution_options(populate_existing=True)
    ).one()
    return McpAccessRead(
        edit_epoch=epoch,
        edit_version=1 if config is None else config.vault_edit_version,
        enabled=bool(settings.mcp_public_url),
        address=_saved_address(config),
    )


def update_access(
    session: Session,
    update: McpAccessUpdate,
    *,
    actor: User,
    base: EditingBase | None,
) -> McpAccessRead:
    with rollback_on_failure(session):
        config = derivative_policy.lock(session)
        config_edits.claim(session, actor, config, base)
        config.mcp_enabled = update.enabled
        if isinstance(update, McpAccessOn):
            config.mcp_public_url = mcp_resource(update.address)
        session.add(config)
        session.commit()
        current = derivative_policy.lock(session)
        try:
            apply_mcp_overlay(current)
        finally:
            session.rollback()
        return read_access(session)
