"""Filament levels of the spools recorded in printers' loaded feeds.

Fleet cards need to show how full each loaded spool is to anyone who can see
the printer, without exposing the Spoolman inventory, which is restricted to
administrators. This reads only the spools that accessible printers record as
loaded, and returns only their amounts.

A recorded spool number cannot prove which inventory supplied it. A level is
therefore reported only when the current inventory's spool also has the
filament recorded on the feed. A missing filament means no level, not a guess.

The inventory list is cached in-process for a short time per Spoolman target,
so a fleet page that refreshes often makes at most one Spoolman request a
minute. The cache is a latency aid only and holds no durable state.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import Printer
from app.db.models.printing import MaterialSlotState, PrinterMaterialSlot
from app.db.scopes import live
from app.modules.printing import spoolman, spoolman_editing
from app.modules.printing.printer_fit import effective_physical_slots
from app.schemas.fleet import FleetSpoolLevel, FleetSpoolLevels

CACHE_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class _Stock:
    filament_id: int | None
    remaining_weight: float | None
    used_weight: float | None


@dataclass(frozen=True, slots=True)
class _Snapshot:
    target: str
    fetched_monotonic: float
    read_at: datetime
    spools: dict[int, _Stock]


_cache: _Snapshot | None = None
_lock = asyncio.Lock()


def reset_cache() -> None:
    """Forget the cached inventory (tests, or after a connection change)."""
    global _cache
    _cache = None


def _amount(raw: Any) -> float | None:
    return (
        float(raw)
        if isinstance(raw, int | float) and not isinstance(raw, bool)
        else None
    )


def _stock(raw: dict[str, Any]) -> _Stock:
    filament = raw.get("filament")
    filament_id = filament.get("id") if isinstance(filament, dict) else None
    return _Stock(
        filament_id if isinstance(filament_id, int) else None,
        _amount(raw.get("remaining_weight")),
        _amount(raw.get("used_weight")),
    )


async def _inventory(
    client: spoolman.SpoolmanClient, target: str
) -> tuple[datetime, dict[int, _Stock]]:
    global _cache
    async with _lock:
        cached = _cache
        if (
            cached is not None
            and cached.target == target
            and time.monotonic() - cached.fetched_monotonic < CACHE_SECONDS
        ):
            return cached.read_at, cached.spools
        raw = await client.list_spools()
        spools = {item["id"]: _stock(item) for item in raw}
        _cache = _Snapshot(target, time.monotonic(), utcnow(), spools)
        return _cache.read_at, spools


def _tracked_slots(
    session: Session, printer_ids: Collection[int]
) -> list[PrinterMaterialSlot]:
    if not printer_ids:
        return []
    printers = session.exec(
        select(Printer).where(col(Printer.id).in_(printer_ids), live(Printer))
    ).all()
    # Read every feed: a current printer report outranks a manual entry with
    # the same key, so filtering before that precedence would resurrect it.
    rows = session.exec(
        select(PrinterMaterialSlot).where(
            col(PrinterMaterialSlot.printer_id).in_(printer_ids)
        )
    ).all()
    tracked: list[PrinterMaterialSlot] = []
    for printer in printers:
        own = (row for row in rows if row.printer_id == printer.id)
        tracked.extend(
            row
            for row in effective_physical_slots(printer, own)
            if row.state == MaterialSlotState.LOADED
            and row.spool_id is not None
            and row.spool_filament_id is not None
        )
    return tracked


async def read_levels(
    session: Session, printer_ids: Collection[int]
) -> FleetSpoolLevels:
    slots = _tracked_slots(session, printer_ids)
    edit, config = spoolman_editing.read(session)
    target = spoolman_editing.inventory_target(edit, config)
    if config is None or not config.spoolman_enabled or target is None:
        return FleetSpoolLevels(status="not_configured", read_at=None, levels=[])
    if not slots:
        return FleetSpoolLevels(status="available", read_at=None, levels=[])
    assert config.spoolman_base_url
    client = spoolman.SpoolmanClient(config.spoolman_base_url, config.spoolman_api_key)
    # Release the read transaction before waiting on the network.
    session.rollback()
    try:
        read_at, spools = await _inventory(client, target)
    except spoolman.SpoolmanError:
        return FleetSpoolLevels(status="unavailable", read_at=None, levels=[])
    levels = []
    for slot in slots:
        assert slot.spool_id is not None
        stock = spools.get(slot.spool_id)
        if stock is None or stock.filament_id != slot.spool_filament_id:
            continue
        levels.append(
            FleetSpoolLevel(
                printer_id=slot.printer_id,
                slot_key=slot.slot_key,
                spool_id=slot.spool_id,
                remaining_weight=stock.remaining_weight,
                used_weight=stock.used_weight,
            )
        )
    return FleetSpoolLevels(status="available", read_at=read_at, levels=levels)
