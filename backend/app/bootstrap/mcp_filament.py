"""MCP tools that say how much filament is left and what is running out."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Iterable
from enum import StrEnum
from typing import Annotated

from httpx import Response
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field, TypeAdapter

from app.api.v1.spoolman import SpoolRead
from app.schemas.fleet import FleetSpoolLevels, FleetSummary

ReadOnly = ToolAnnotations(read_only_hint=True)
LOW_SPOOL_PERCENT = 15.0
_SPOOLS = TypeAdapter(list[SpoolRead])


class StockLevel(StrEnum):
    LOW = "low"
    UNKNOWN = "unknown"
    OK = "ok"


_URGENCY = {level: rank for rank, level in enumerate(StockLevel)}


def remaining_percent(remaining: float | None, used: float | None) -> float | None:
    """Share of its net filament a Spoolman spool still holds, as the app shows it."""
    if remaining is None or used is None:
        return None
    if remaining <= 0:
        return 0.0
    return min(100.0, remaining / (remaining + max(used, 0.0)) * 100)


def stock_level(percent: float | None, low_percent: float) -> StockLevel:
    if percent is None:
        return StockLevel.UNKNOWN
    return StockLevel.LOW if percent <= low_percent else StockLevel.OK


def loaded_filament(
    summary: FleetSummary, levels: FleetSpoolLevels, low_percent: float
) -> list[dict[str, object]]:
    amounts = {
        (row.printer_id, row.slot_key, row.spool_id): row for row in levels.levels
    }
    rows: list[tuple[StockLevel, dict[str, object]]] = []
    for printer in summary.printers:
        for slot in printer.loaded_material_slots:
            amount = (
                amounts.get((printer.printer_id, slot.slot_key, slot.spool_id))
                if slot.spool_id is not None
                else None
            )
            tracked = (
                remaining_percent(amount.remaining_weight, amount.used_weight)
                if amount is not None
                else None
            )
            percent = tracked if tracked is not None else slot.remain_percent
            level = stock_level(percent, low_percent)
            rows.append(
                (
                    level,
                    {
                        "level": level,
                        "printer_id": printer.printer_id,
                        "printer_name": printer.name,
                        "slot": slot.label,
                        "material": slot.material_type,
                        "brand": slot.material_brand,
                        "color_hex": slot.color_hex,
                        "spool_id": slot.spool_id,
                        "spool_name": slot.spool_name,
                        "remaining_g": amount.remaining_weight if amount else None,
                        "remaining_percent": round(percent, 1)
                        if percent is not None
                        else None,
                        "percent_source": None
                        if percent is None
                        else "printer"
                        if tracked is None
                        else "spoolman",
                    },
                )
            )
    return [row for _, row in sorted(rows, key=lambda item: _URGENCY[item[0]])]


def _filament_level(
    spools: list[SpoolRead], available: list[float], reorder_below_g: float | None
) -> StockLevel:
    if reorder_below_g is not None:
        if sum(available) >= reorder_below_g:
            return StockLevel.OK
        return StockLevel.UNKNOWN if len(available) < len(spools) else StockLevel.LOW
    levels = {
        stock_level(
            remaining_percent(spool.remaining_weight, spool.used_weight),
            LOW_SPOOL_PERCENT,
        )
        for spool in spools
    }
    if StockLevel.OK in levels:
        return StockLevel.OK
    return StockLevel.UNKNOWN if StockLevel.UNKNOWN in levels else StockLevel.LOW


def filament_stock(
    spools: Iterable[SpoolRead], reorder_below_g: float | None
) -> list[dict[str, object]]:
    """One row per filament, since a low spool with a full spare needs no order.

    A spool without a filament cannot be a spare for another, so it stands alone.
    """
    groups: defaultdict[tuple[int | None, int | None], list[SpoolRead]] = defaultdict(
        list
    )
    for spool in spools:
        identified = spool.filament_id is not None
        groups[spool.filament_id, None if identified else spool.id].append(spool)
    rows: list[tuple[tuple[int, str, str, int], dict[str, object]]] = []
    for members in groups.values():
        members.sort(key=lambda spool: spool.id)
        first = members[0]
        known = [
            max(spool.remaining_weight, 0.0)
            for spool in members
            if spool.remaining_weight is not None
        ]
        level = _filament_level(members, known, reorder_below_g)
        rows.append(
            (
                (
                    _URGENCY[level],
                    (first.material or "").casefold(),
                    (first.name or "").casefold(),
                    first.id,
                ),
                {
                    "level": level,
                    "filament_id": first.filament_id,
                    "name": first.name,
                    "vendor": first.vendor_name,
                    "material": first.material,
                    "color_hex": first.color_hex,
                    "remaining_g": round(sum(known), 1) if known else None,
                    "spools_without_weight": len(members) - len(known),
                    "spools": [
                        {
                            "id": spool.id,
                            "remaining_g": spool.remaining_weight,
                            "location": spool.location,
                        }
                        for spool in members
                    ],
                },
            )
        )
    return [row for _, row in sorted(rows, key=lambda item: item[0])]


def _counts(rows: list[dict[str, object]]) -> dict[str, int]:
    found = Counter(row["level"] for row in rows)
    return {level.value: found[level] for level in StockLevel}


def _needs_a_look(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    return [row for row in rows if row["level"] != StockLevel.OK]


def register_filament_tools(
    server: MCPServer[object], request: Callable[..., Awaitable[Response]]
) -> None:
    @server.tool(annotations=ReadOnly)
    async def get_loaded_filament(
        only_low: bool = False,
        low_percent: Annotated[float, Field(ge=0, le=100)] = LOW_SPOOL_PERCENT,
    ) -> dict[str, object]:
        """Read how much filament is left in each loaded slot of the accessible printers. only_low hides the slots with enough and keeps the unknown ones, whose amount nobody recorded: report them as unknown, never as full or empty. spoolman says if the inventory could be read. Amounts do not subtract queued prints. A low slot may have a spare on the shelf, so use get_filament_inventory before advising a purchase."""
        summary = FleetSummary.model_validate(
            (await request("GET", "fleet/summary")).json()
        )
        levels = FleetSpoolLevels.model_validate(
            (await request("GET", "fleet/spool-levels")).json()
        )
        rows = loaded_filament(summary, levels, low_percent)
        return {
            "spoolman": levels.status,
            "read_at": levels.read_at,
            "low_percent": low_percent,
            "counts": _counts(rows),
            "slots": _needs_a_look(rows) if only_low else rows,
        }

    @server.tool(annotations=ReadOnly)
    async def get_filament_inventory(
        only_reorder: bool = False,
        reorder_below_g: Annotated[float, Field(gt=0, le=1_000_000)] | None = None,
        limit: Annotated[int, Field(ge=1, le=200)] = 50,
        offset: Annotated[int, Field(ge=0, le=2**31 - 1)] = 0,
    ) -> dict[str, object]:
        """Read the Spoolman inventory grouped by filament to decide what to reorder. Requires admin approval. A filament is low when every one of its spools is at or below 15%, or when its spools together hold less than reorder_below_g. PrintStash saves no reorder point, so ask the user for one if they need it. only_reorder hides filaments with enough and keeps the unknown ones, which need weighing. No filaments means no active spools or that Spoolman is off. Amounts do not subtract queued prints, and finished filaments archived in Spoolman are not listed."""
        spools = _SPOOLS.validate_python(
            (await request("GET", "spoolman/spools")).json()
        )
        rows = filament_stock(spools, reorder_below_g)
        shown = _needs_a_look(rows) if only_reorder else rows
        return {
            "reorder_below_g": reorder_below_g,
            "counts": _counts(rows),
            "total": len(shown),
            "filaments": shown[offset : offset + limit],
        }
