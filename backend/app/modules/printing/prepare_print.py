"""Read-only material review for a selected revision, plate and printer."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Protocol, cast, runtime_checkable

from printstash_core.gcode import parse
from printstash_core.gcode.models import MaterialRequirement
from printstash_core.printers import ProviderError

from app.core.errors import OperationError
from app.db.models import File
from app.modules.media.sliced_gcode import plate_toolpath
from app.modules.media.three_mf_preview import EmbeddedGcodeError
from app.modules.printing.loaded_spool_plan import (
    LoadedSlot,
    LoadedSlotMatch,
    SlotState,
    match_loaded_slot,
)
from app.modules.printing.spoolman import SpoolmanClient, SpoolmanError
from app.modules.storage.artifact_content import ArtifactContentError, resolve
from app.schemas.materials import PrinterMaterialStateRead


@runtime_checkable
class LoadedFeedClient(Protocol):
    async def observe_loaded_feeds(
        self, catalog_url: str | None
    ) -> tuple[LoadedSlot, ...] | None: ...


@dataclass(frozen=True)
class PreparedTool:
    requirement: MaterialRequirement
    match: LoadedSlotMatch


@dataclass(frozen=True)
class PreparePrintRead:
    slots: tuple[LoadedSlot, ...]
    tools: tuple[PreparedTool, ...]


def read_tool_requirements(
    file: File, plate_index: int | None
) -> tuple[MaterialRequirement, ...]:
    """Use the same selected bytes as dispatch, including for older Revisions."""
    try:
        with resolve(file).materialize() as source:
            if plate_index is None:
                metadata = parse(source)
            else:
                with plate_toolpath(source, plate_index) as toolpath:
                    metadata = parse(toolpath)
    except ArtifactContentError, EmbeddedGcodeError, OperationError:
        return ()
    return (metadata.material_requirements or ()) if metadata.tool_use_confirmed else ()


def _recorded_slots(state: PrinterMaterialStateRead) -> tuple[LoadedSlot, ...]:
    # Material compatibility can consider shared feed pools. That is not evidence
    # about actual firmware routing, so only the explicitly configured tool links
    # from an operator-maintained state can be used here.
    return tuple(
        LoadedSlot(
            key=f"{row.source.value}:{row.slot_key}",
            label=row.label,
            tool_indexes=(
                (int(key[4:]),)
                if row.source.value == "manual"
                and (key := row.tool_key or "").startswith("tool")
                and key[4:].isascii()
                and key[4:].isdigit()
                else ()
            ),
            state="stale" if row.stale else cast(SlotState, row.state.value),
            spool_id=row.spool_id,
            material=row.material_type,
            spool_name=row.spool_name,
            spool_filament_id=row.spool_filament_id,
            color_hex=row.color_hex,
        )
        for row in state.slots
    )


async def _read_catalog(slot: LoadedSlot, inventory: SpoolmanClient) -> LoadedSlot:
    if slot.spool_id is None or slot.state != "loaded":
        return slot
    try:
        details = await inventory.get_spool(slot.spool_id)
    except SpoolmanError:
        return replace(slot, tool_indexes=())
    if details.get("id") != slot.spool_id or details.get("archived"):
        return replace(slot, tool_indexes=())
    filament = details.get("filament")
    if not isinstance(filament, Mapping):
        return replace(slot, tool_indexes=())
    name = filament.get("name")
    material = filament.get("material")
    color = filament.get("color_hex")
    remaining = details.get("remaining_weight")
    filament_id = filament.get("id")
    return replace(
        slot,
        material=material if isinstance(material, str) else slot.material,
        spool_name=name if isinstance(name, str) else slot.spool_name,
        spool_filament_id=filament_id if type(filament_id) is int else None,
        color_hex=f"#{color.lstrip('#').upper()}"
        if isinstance(color, str) and color
        else slot.color_hex,
        remaining_weight_g=float(remaining)
        if isinstance(remaining, (int, float)) and not isinstance(remaining, bool)
        else None,
    )


async def prepare_print(
    state: PrinterMaterialStateRead,
    provider: object,
    inventory: SpoolmanClient | None,
    requirements: tuple[MaterialRequirement, ...],
) -> PreparePrintRead:
    slots = _recorded_slots(state)
    if state.provider_sync_enabled and isinstance(provider, LoadedFeedClient):
        try:
            async with asyncio.timeout(5):
                observed = await provider.observe_loaded_feeds(
                    inventory.base_url if inventory else None
                )
        except ProviderError, TimeoutError:
            observed = None
        if observed is not None:
            slots = observed
    if inventory:
        slots = tuple(
            await asyncio.gather(*(_read_catalog(slot, inventory) for slot in slots))
        )
    else:
        slots = tuple(replace(slot, tool_indexes=()) for slot in slots)
    return PreparePrintRead(
        slots=slots,
        tools=tuple(
            PreparedTool(
                requirement,
                match_loaded_slot(
                    requirement.tool_index, requirement.material_type, slots
                ),
            )
            for requirement in requirements
        ),
    )
