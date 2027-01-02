"""Provider observations and the SQL fence shared by stock writers."""

import hashlib
import json
from collections.abc import Collection
from dataclasses import astuple
from datetime import timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import (
    LocalSpool,
    SpoolReservationFence,
    SpoolReservationSettings,
    SystemConfig,
    User,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.printing import spoolman, spoolman_editing
from app.modules.printing.spool_inventory import source as inventory_source
from app.schemas.editing import EditingBase

from .types import ObservedSpool, StockActor, StockObservation

_MAX_AGE = timedelta(seconds=60)


def lock_stock(session: Session) -> None:
    begin_write(session, immediate=True)
    session.exec(
        select(col(SystemConfig.id)).where(col(SystemConfig.id) == 1).with_for_update()
    ).one_or_none()


def settings_row(
    session: Session, *, mutable: bool = False
) -> SpoolReservationSettings:
    if not mutable:
        return session.get(SpoolReservationSettings, 1, populate_existing=True) or (
            SpoolReservationSettings()
        )
    locked = (
        select(SpoolReservationSettings)
        .where(col(SpoolReservationSettings.id) == 1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    row = session.exec(locked).one_or_none()
    if row is not None:
        return row
    # The installation margin exists even before a Spoolman connection has
    # been configured. Initialization must serialize in that case too.
    session.execute(
        text(
            "INSERT INTO spool_reservation_settings (id, margin_g, margin_version, clock, last_observation)"
            " VALUES (1, '0', 1, 0, 0) ON CONFLICT (id) DO NOTHING"
        )
    )
    return session.exec(locked).one()


def _inventory_admins():
    return select(col(User.id)).where(
        col(User.is_active).is_(True),
        col(User.is_superuser).is_(True),
        live(User),
    )


def eligible_requesters(
    session: Session, user_ids: Collection[int], *, lock: bool = False
) -> set[int]:
    """A reviewer cannot lend their inventory access to another user's job."""
    if not user_ids:
        return set()
    query = _inventory_admins().where(col(User.id).in_(user_ids))
    if lock:
        query = query.order_by(col(User.id)).with_for_update(read=True)
    return {user_id for user_id in session.exec(query) if user_id is not None}


def require_actor(session: Session, actor: StockActor, *, lock: bool = False) -> None:
    query = _inventory_admins().where(
        col(User.id) == actor.user_id,
        col(User.auth_version) == actor.auth_version,
    )
    if lock:
        query = query.with_for_update(read=True)
    if session.exec(query).one_or_none() is None:
        raise OperationError("spoolman_permission_denied", kind=ErrorKind.FORBIDDEN)


def connection(session: Session, target: str) -> tuple[EditingBase, SystemConfig]:
    edit, config = spoolman_editing.read(session)
    if config is None or target != inventory_source.stock_target(edit, config):
        raise OperationError(
            "spool_selection_target_changed", kind=ErrorKind.PRECONDITION_FAILED
        )
    return edit, config


def _normalized(raw: Any) -> str | None:
    return raw.strip() or None if isinstance(raw, str) else None


def normalize_material(raw: str | None) -> str | None:
    value = _normalized(raw)
    return value.casefold() if value is not None else None


def normalize_color(raw: str | None) -> str | None:
    value = _normalized(raw)
    if value is None:
        return None
    digits = value.removeprefix("#")
    if len(digits) not in {6, 8} or any(
        d not in "0123456789abcdefABCDEF" for d in digits
    ):
        return None
    return "#" + digits[:6].upper()


def _spool(raw: dict[str, Any]) -> ObservedSpool:
    # list_spools validates the complete provider response before returning.
    filament = raw.get("filament") or {}
    remaining = raw.get("remaining_weight")
    return ObservedSpool(
        raw["id"],
        filament.get("id"),
        normalize_material(filament.get("material")),
        normalize_color(filament.get("color_hex")),
        _normalized(raw.get("name")) or _normalized(filament.get("name")),
        _normalized(raw.get("location")),
        Decimal(str(remaining)) if remaining is not None and remaining >= 0 else None,
    )


def _local_spools(session: Session) -> dict[int, ObservedSpool]:
    return {
        roll.id: ObservedSpool(
            roll.id,
            None,
            normalize_material(roll.material),
            normalize_color(roll.color_hex),
            roll.name,
            roll.location,
            Decimal(roll.remaining_mg) / 1000,
        )
        for roll in session.exec(
            select(LocalSpool)
            .where(col(LocalSpool.archived).is_(False))
            .execution_options(populate_existing=True)
        )
        if roll.id is not None
    }


def _digest(spools: dict[int, ObservedSpool]) -> str:
    serialized = json.dumps(
        [astuple(spools[key]) for key in sorted(spools)], default=str
    ).encode()
    return hashlib.sha256(serialized).hexdigest()


async def observe(actor: StockActor, selection_target: str) -> StockObservation:
    factory = get_session_factory()
    with factory.session() as session:
        lock_stock(session)
        require_actor(session, actor, lock=True)
        edit, config = connection(session, selection_target)
        row = settings_row(session, mutable=True)
        row.clock += 1
        ticket = row.clock
        if config.local_inventory_enabled:
            started = utcnow()
            spools = _local_spools(session)
            row.observation_digest = _digest(spools)
            row.last_observation = ticket
            result = StockObservation(
                selection_target,
                actor,
                edit.edit_version,
                ticket,
                started,
                started + _MAX_AGE,
                spools,
                row.observation_digest,
            )
            session.commit()
            return result
        assert config.spoolman_base_url
        client = spoolman.SpoolmanClient(
            config.spoolman_base_url, config.spoolman_api_key
        )
        session.add(row)
        session.commit()
    started = utcnow()
    try:
        raw = await client.list_spools()
        spools = {item["id"]: _spool(item) for item in raw}
        digest = _digest(spools)
    except spoolman.SpoolmanError:
        started = None
        spools = {}
        digest = None
    with factory.session() as session:
        lock_stock(session)
        require_actor(session, actor, lock=True)
        current, _ = connection(session, selection_target)
        if current != edit:
            raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
        row = settings_row(session, mutable=True)
        if ticket > row.last_observation:
            row.last_observation = ticket
            row.observation_digest = digest
            session.add(row)
        session.commit()
    return StockObservation(
        selection_target,
        actor,
        edit.edit_version,
        ticket,
        started,
        started + _MAX_AGE if started is not None else None,
        spools,
        digest,
    )


def require_observation(
    session: Session, actor: StockActor, observation: StockObservation, *, lock: bool
) -> SpoolReservationSettings:
    require_actor(session, actor, lock=lock)
    edit, _ = connection(session, observation.selection_target)
    if actor != observation.actor:
        raise OperationError("spoolman_permission_denied", kind=ErrorKind.FORBIDDEN)
    if edit.edit_version != observation.settings_version:
        raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
    if inventory_source.is_local_target(
        observation.selection_target
    ) and observation.spools != _local_spools(session):
        raise OperationError("stock_selection_changed", kind=ErrorKind.CONFLICT)
    return settings_row(session)


def stage_accounting_change(
    session: Session, selection_target: str, spool_id: int
) -> None:
    lock_stock(session)
    invalidate_spools(session, selection_target, (spool_id,))


def invalidate_spools(
    session: Session, selection_target: str, spool_ids: Collection[int]
) -> None:
    """Fence all affected rolls in one transaction under the stock mutex."""
    if not spool_ids:
        return
    row = settings_row(session, mutable=True)
    row.clock += 1
    fences = {
        fence.spool_id: fence
        for fence in session.exec(
            select(SpoolReservationFence).where(
                SpoolReservationFence.selection_target == selection_target,
                col(SpoolReservationFence.spool_id).in_(sorted(spool_ids)),
            )
        )
    }
    for spool_id in sorted(spool_ids):
        fence = fences.get(spool_id)
        if fence is None:
            fence = SpoolReservationFence(
                selection_target=selection_target,
                spool_id=spool_id,
                invalidated=row.clock,
            )
        else:
            fence.invalidated = row.clock
        session.add(fence)
    session.add(row)
    session.flush()
