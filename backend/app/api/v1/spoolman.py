"""Spoolman integration — superuser config + read-only inventory proxy.

The connection config carries an optional secret (API key); reads mask it and
updates preserve a stored secret when re-sent blank, mirroring the S3/MakerWorld
secret handling in :mod:`app.api.v1.config`. Inventory reads use the saved
connection and report provider failures without exposing provider response text.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

from app.api.edit_preconditions import edit_precondition
from app.api.v1 import spoolman_consumption
from app.core.logging import get_logger
from app.core.security import allow_mcp_administration, require_superuser
from app.db.models import User
from app.db.session import get_session
from app.modules.administration import config_repository, runtime_config
from app.modules.printing import (
    filament_sync,
    spool_consumption_admin,
    spoolman_editing,
)
from app.modules.printing.spool_inventory import source as inventory_source
from app.modules.printing.spool_inventory import stock
from app.modules.printing.spoolman import (
    SpoolmanClient,
    SpoolmanError,
    SpoolmanFailure,
    require_spoolman_address,
)
from app.schemas.editing import EditingBase, EditPrecondition

logger = get_logger(__name__)

router = APIRouter(prefix="/spoolman", tags=["spoolman"])
router.include_router(spoolman_consumption.router)

# Placeholder the UI sends back for an unchanged secret (matches config.py).
_SECRET_MASK = "********"


# --------------------------------------------------------------------------- #
# schemas
# --------------------------------------------------------------------------- #
class SpoolmanStatus(EditingBase):
    local_inventory: bool = False
    enabled: bool = False
    base_url: Optional[str] = None
    has_api_key: bool = False
    write_enabled: bool = False
    write_force: bool = Field(default=False, deprecated=True)
    # Filled in by a live probe when enabled + configured.
    connected: bool = False
    version: Optional[str] = None
    error: Optional[SpoolmanFailure] = None
    http_status: Optional[int] = None
    native_hook_detected: bool = Field(default=False, deprecated=True)


class SpoolmanUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: Optional[bool] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    write_enabled: Optional[bool] = None
    write_force: Optional[bool] = Field(default=None, deprecated=True)

    @property
    def connects(self) -> bool:
        """Whether saving this would set up Spoolman rather than clear it."""
        return bool(
            self.enabled
            or self.write_enabled
            or (self.base_url is not None and self.base_url.strip())
            or self.api_key not in (None, "", _SECRET_MASK)
        )


class SpoolmanTestRequest(BaseModel):
    """Optional overrides so the UI can test a typed-but-unsaved connection."""

    model_config = ConfigDict(extra="forbid")

    base_url: Optional[str] = None
    api_key: Optional[str] = None


class SpoolRead(BaseModel):
    id: int
    filament_id: Optional[int] = None
    name: Optional[str] = None
    filament_name: Optional[str] = None
    vendor_name: Optional[str] = None
    material: Optional[str] = None
    color_hex: Optional[str] = None
    cost_per_kg: Optional[float] = None
    remaining_weight: Optional[float] = None
    used_weight: Optional[float] = None
    archived: bool = False
    selection_target: str | None = None
    # Spoolman's free-text slot/bin label — the only thing that distinguishes
    # otherwise-identical spools (same vendor/material/color) in a multi-slot
    # changer (AMS, CANVAS, MMU).
    location: Optional[str] = None


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _spool_from_spoolman(
    raw: Dict[str, Any], selection_target: str | None
) -> SpoolRead:
    """Flatten a Spoolman spool record into our display schema.

    Spoolman nests filament → vendor; we surface the few fields the UI shows.
    """
    filament = raw.get("filament") or {}
    vendor = filament.get("vendor") or {}
    return SpoolRead(
        id=raw["id"],
        filament_id=filament.get("id"),
        name=filament.get("name") or raw.get("name"),
        filament_name=filament.get("name"),
        vendor_name=vendor.get("name"),
        material=filament.get("material"),
        color_hex=filament.get("color_hex"),
        cost_per_kg=filament_sync.cost_per_kg_from_spool(raw, filament),
        remaining_weight=raw.get("remaining_weight"),
        used_weight=raw.get("used_weight"),
        archived=raw.get("archived", False),
        selection_target=selection_target,
        location=raw.get("location"),
    )


async def _probe(client: SpoolmanClient) -> Dict[str, Any]:
    """Report health for this Spoolman connection."""
    out: Dict[str, Any] = {
        "connected": False,
        "version": None,
        "error": None,
        "http_status": None,
        "native_hook_detected": False,
    }
    try:
        info = await client.health_check()
        out["connected"] = True
        out["version"] = info.get("version") if isinstance(info, dict) else None
    except SpoolmanError as exc:
        logger.info("Spoolman probe failed: %s", exc)
        out["error"] = exc.code
        out["http_status"] = exc.http_status
    return out


# --------------------------------------------------------------------------- #
# config
# --------------------------------------------------------------------------- #
@router.get(
    "",
    dependencies=[Depends(require_superuser)],
    summary="Spoolman connection status + config",
)
async def get_status(
    response: Response, session: Session = Depends(get_session)
) -> SpoolmanStatus:
    result, key = _status_snapshot(session)
    response.headers["ETag"] = spoolman_editing.etag(result)
    return await _probe_status(result, key)


def _status_snapshot(session: Session) -> tuple[SpoolmanStatus, str | None]:
    base, config = spoolman_editing.read(session)
    result = SpoolmanStatus(
        **base.model_dump(),
        local_inventory=bool(config and config.local_inventory_enabled),
        enabled=False if config is None else config.spoolman_enabled,
        base_url=None if config is None else config.spoolman_base_url,
        has_api_key=bool(config and config.spoolman_api_key),
        write_enabled=False if config is None else config.spoolman_write_enabled,
    )
    return result, None if config is None else config.spoolman_api_key


async def _probe_status(result: SpoolmanStatus, key: str | None) -> SpoolmanStatus:
    if result.enabled and result.base_url:
        probe = await _probe(SpoolmanClient(result.base_url, key))
        result.connected = probe["connected"]
        result.version = probe["version"]
        result.error = probe["error"]
        result.http_status = probe["http_status"]
    return result


@router.put(
    "",
    dependencies=[Depends(require_superuser)],
    summary="Update Spoolman connection + toggles",
)
async def update_status(
    body: SpoolmanUpdate,
    response: Response,
    session: Session = Depends(get_session),
    actor: User = Depends(require_superuser),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> SpoolmanStatus:
    if body.base_url is not None:
        try:
            require_spoolman_address(body.base_url.strip())
        except SpoolmanError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=exc.public_detail()
            ) from exc
    base = spoolman_editing.expected_base(precondition)
    config = config_repository.get_or_create(session, commit=False)
    session.flush()
    spoolman_editing.claim(session, actor, config, base)
    if body.connects:
        inventory_source.refuse_while_local(config)
    was_enabled = config.spoolman_enabled
    if body.base_url is not None or body.api_key is not None:
        changes = {}
        if body.base_url is not None:
            changes["base_url"] = body.base_url
        if body.api_key not in (None, _SECRET_MASK):
            changes["api_key"] = body.api_key
        runtime_config.set_spoolman_config(session, **changes, commit=False)
    if body.write_enabled is not None:
        runtime_config.set_spoolman_write_enabled(
            session, body.write_enabled, commit=False
        )
    if body.enabled is not None:
        runtime_config.set_spoolman_enabled(session, body.enabled, commit=False)
    result, key = _status_snapshot(session)
    session.commit()
    response.headers["ETag"] = spoolman_editing.etag(result)
    # Preserve the existing enable-time synchronization contract after the atomic save.
    if body.enabled and not was_enabled:
        try:
            await filament_sync.sync_from_spoolman(session)
        except SpoolmanError as exc:
            logger.warning("initial Spoolman filament sync skipped: %s", exc)
    return await _probe_status(result, key)


@router.post(
    "/sync-filaments",
    dependencies=[Depends(require_superuser)],
    summary="Import/refresh local filament presets from Spoolman",
)
async def sync_filaments(session: Session = Depends(get_session)) -> Dict[str, Any]:
    try:
        result = await filament_sync.sync_from_spoolman(session)
    except SpoolmanError as exc:
        logger.warning("Spoolman filament sync failed: %s", exc)
        switched_off = exc.code in (
            SpoolmanFailure.DISABLED,
            SpoolmanFailure.NOT_CONFIGURED,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST
            if switched_off
            else status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=exc.public_detail(),
        ) from exc
    return result.as_dict()


@router.post(
    "/test",
    dependencies=[Depends(require_superuser)],
    summary="Test the configured Spoolman connection",
)
async def test_connection(
    body: Optional[SpoolmanTestRequest] = None,
    session: Session = Depends(get_session),
) -> Dict[str, Any]:
    # Test the values typed into the form when provided, so the user can verify
    # a connection before committing it with Save. Fall back to the stored
    # config (and preserve the saved key when the UI re-sends the mask/blank).
    config = runtime_config.spoolman_config(session)
    base_url = (body.base_url if body and body.base_url else None) or config.get(
        "base_url"
    )
    if not base_url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Spoolman base URL is not configured",
        )
    api_key = config.get("api_key")
    if body and body.api_key not in (None, _SECRET_MASK):
        api_key = body.api_key
    return await _probe(SpoolmanClient(base_url, api_key))


# --------------------------------------------------------------------------- #
# inventory (read-only proxy)
# --------------------------------------------------------------------------- #
def _require_inventory_base(expected: EditingBase | None, current: EditingBase) -> None:
    if expected is not None and current != expected:
        raise HTTPException(
            status_code=status.HTTP_412_PRECONDITION_FAILED, detail="edit_conflict"
        )


@router.get(
    "/spools",
    dependencies=[Depends(require_superuser)],
    summary="Spoolman spool inventory",
)
@allow_mcp_administration
async def list_spools(
    include_archived: bool = False,
    actor: User = Depends(require_superuser),
    session: Session = Depends(get_session),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> List[SpoolRead]:
    assert actor.id is not None
    actor_id, auth_version = actor.id, actor.auth_version
    expected = spoolman_editing.expected_base(precondition)
    edit, config = spoolman_editing.read(session)
    _require_inventory_base(expected, edit)
    if config is not None and config.local_inventory_enabled:
        target = inventory_source.stock_target(edit, config)
        return [
            SpoolRead(
                id=roll.id,
                name=roll.name,
                vendor_name=roll.vendor,
                material=roll.material,
                color_hex=roll.color_hex,
                cost_per_kg=roll.specifications.price * 1000 / roll.initial_g
                if roll.specifications and roll.specifications.price is not None
                else None,
                remaining_weight=roll.remaining_g,
                used_weight=max(0, round(roll.initial_g - roll.remaining_g, 3)),
                location=roll.location,
                archived=roll.archived,
                selection_target=target,
            )
            for roll in stock.inventory(session).spools
            if include_archived or not roll.archived
        ]
    if config is None or not config.spoolman_enabled:
        return []
    target = spoolman_editing.inventory_target(edit, config)
    try:
        # Capture the token and request connection from the same DB snapshot.
        # A configuration edit during the request cannot relabel its rows.
        if not config.spoolman_base_url:
            raise SpoolmanError(
                "Spoolman base URL is not configured",
                code=SpoolmanFailure.NOT_CONFIGURED,
            )
        client = SpoolmanClient(config.spoolman_base_url, config.spoolman_api_key)
        session.rollback()
        result: list[dict[str, Any]] | SpoolmanError = await client.list_spools(
            include_archived=include_archived
        )
    except SpoolmanError as exc:
        result = exc
    # A provider failure can belong to a superseded administrator or connection.
    spool_consumption_admin.require_current_admin(session, actor_id, auth_version)
    current, _ = spoolman_editing.read(session)
    if current.edit_epoch != edit.edit_epoch:
        raise HTTPException(status_code=412, detail="spool_selection_target_changed")
    _require_inventory_base(expected, current)
    if isinstance(result, SpoolmanError):
        # An outage is not an empty inventory: say so, so pickers can offer Retry.
        logger.warning("Spoolman spool list unavailable (%s)", result.code)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=result.public_detail(),
        ) from result
    return [_spool_from_spoolman(spool, target) for spool in result]
