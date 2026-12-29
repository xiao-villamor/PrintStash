"""Record the feeds and nozzles a printer reports as loaded.

Each report replaces what its own source said before and never touches a
manual assignment or another source. The printer's version moves only when a
reported fact changes, so a repeated report leaves a manual edit in progress
valid.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from printstash_core.printers.material_stations import (
    StationReport,
    StationSlots,
    StationUnread,
)
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    MaterialPresenceBasis,
    MaterialSlotState,
    MaterialSource,
    Printer,
    PrinterMaterialSlot,
    PrinterProvider,
    PrinterTool,
)
from app.db.session import SessionFactory
from app.modules.printing import spool_consumption
from app.modules.printing.materials import STATION_SOURCES
from app.modules.printing.printer_reports import reported_text


def record_material_report(
    session_factory: SessionFactory,
    printer_id: int,
    slots: list[object],
    tools: list[object] | None = None,
    *,
    provider: PrinterProvider | None = None,
) -> bool:
    """Record one provider report, or return False when it does not apply."""
    with session_factory.session() as session:
        printer = _reporting_printer(session, printer_id, provider)
        if printer is None:
            return False
        source = (
            MaterialSource.BAMBU_AMS
            if printer.provider == PrinterProvider.BAMBU_LAN
            else MaterialSource.MOONRAKER_SPOOLMAN
        )
        existing = {
            row.slot_key: row
            for row in session.exec(
                select(PrinterMaterialSlot).where(
                    PrinterMaterialSlot.printer_id == printer_id,
                    PrinterMaterialSlot.source == source,
                )
            ).all()
        }
        now = utcnow()
        facts_changed = _record_slots(session, printer_id, source, existing, slots, now)
        if tools is not None:
            facts_changed |= _record_tools(session, printer_id, source, tools, now)
        if facts_changed:
            printer.updated_at = now
        session.commit()
        return True


def record_station_report(
    session_factory: SessionFactory,
    printer_id: int,
    report: StationReport,
    *,
    provider: PrinterProvider | None = None,
) -> bool:
    """Record what one printer said about its material station.

    A printer has one station, so the slots of any other one leave with this
    report. An unread station keeps its slots without a current observation,
    which every reader treats as stale.
    """
    with session_factory.session() as session:
        printer = _reporting_printer(session, printer_id, provider)
        if printer is None:
            return False
        rows = session.exec(
            select(PrinterMaterialSlot).where(
                PrinterMaterialSlot.printer_id == printer_id,
                col(PrinterMaterialSlot.source).in_(STATION_SOURCES),
            )
        ).all()
        now = utcnow()
        facts_changed = False
        if isinstance(report, StationUnread):
            for row in rows:
                facts_changed |= row.observed_at is not None
                row.observed_at = None
                session.add(row)
        else:
            source, slots = (
                (MaterialSource(report.station.value), list(report.slots))
                if isinstance(report, StationSlots)
                else (None, [])
            )
            for row in rows:
                if row.source != source:
                    facts_changed = True
                    session.delete(row)
            if source is not None:
                existing = {row.slot_key: row for row in rows if row.source == source}
                facts_changed |= _record_slots(
                    session, printer_id, source, existing, slots, now
                )
        if facts_changed:
            printer.updated_at = now
        session.commit()
        return True


def _reporting_printer(
    session: Session, printer_id: int, provider: PrinterProvider | None
) -> Printer | None:
    """The locked printer, or None when a report may not be recorded for it."""
    printer = spool_consumption.lock_printer(session, printer_id)
    if (
        printer is None
        or printer.deleted_at is not None
        or not printer.provider_material_sync_enabled
        or (provider is not None and printer.provider != provider)
    ):
        return None
    return printer


def _record_slots(
    session: Session,
    printer_id: int,
    source: MaterialSource,
    existing: dict[str, PrinterMaterialSlot],
    slots: Sequence[object],
    now: datetime,
) -> bool:
    facts_changed = False
    seen: set[str] = set()
    for item in slots:
        if not isinstance(item, dict):
            continue
        if source == MaterialSource.MOONRAKER_SPOOLMAN:
            item = _spool_reference(item)
        elif source in STATION_SOURCES:
            item = {**item, "spool_id": _external_number(item)}
        slot_key = str(item.get("slot_key") or "").strip()
        if not slot_key:
            continue
        seen.add(slot_key)
        previous = existing.get(slot_key)
        row = previous or PrinterMaterialSlot(
            printer_id=printer_id,
            slot_key=slot_key,
            label=str(item.get("label") or slot_key),
            source=source,
        )
        _fill_slot(row, slot_key, item)
        if (
            previous is None
            or row.observed_at is None
            or session.is_modified(row, include_collections=False)
        ):
            facts_changed = True
        row.observed_at = now
        row.updated_at = now
        session.add(row)
    for slot_key, row in existing.items():
        if slot_key not in seen:
            facts_changed = True
            session.delete(row)
    return facts_changed


def _external_number(item: dict) -> int | None:
    number = item.get("external_spool_id")
    return number if type(number) is int and number > 0 else None


def _spool_reference(item: dict) -> dict:
    """Keep only the spool number Moonraker can vouch for."""
    return {
        "slot_key": item.get("slot_key"),
        "label": item.get("label"),
        "tool_key": item.get("tool_key"),
        "spool_id": _external_number(item),
    }


def _fill_slot(row: PrinterMaterialSlot, slot_key: str, item: dict) -> None:
    raw_state = str(item.get("state") or "unknown").lower()
    row.label = str(item.get("label") or slot_key)
    row.tool_key = str(item["tool_key"]) if item.get("tool_key") else None
    row.state = (
        MaterialSlotState(raw_state)
        if raw_state in {state.value for state in MaterialSlotState}
        else MaterialSlotState.UNKNOWN
    )
    row.presence_basis = MaterialPresenceBasis(
        item.get("presence_basis", MaterialPresenceBasis.UNKNOWN)
    )
    row.material_type = (
        str(item["material_type"]).strip() if item.get("material_type") else None
    )
    row.material_brand = (
        str(item["material_brand"]).strip() if item.get("material_brand") else None
    )
    color = str(item.get("color_hex") or "").strip().upper().lstrip("#")
    row.color_hex = (
        f"#{color[:6]}"
        if len(color) >= 6 and all(char in "0123456789ABCDEF" for char in color[:6])
        else None
    )
    row.tray_uuid = reported_text(item.get("tray_uuid"))
    row.tray_info_idx = reported_text(item.get("tray_info_idx"))
    remain = item.get("remain_percent")
    row.remain_percent = remain if type(remain) in (float, int) else None
    row.spool_id = (
        item.get("spool_id") if isinstance(item.get("spool_id"), int) else None
    )
    row.spool_name = str(item["spool_name"]) if item.get("spool_name") else None
    row.spool_filament_id = (
        item.get("spool_filament_id")
        if isinstance(item.get("spool_filament_id"), int)
        else None
    )


def _record_tools(
    session: Session,
    printer_id: int,
    source: MaterialSource,
    tools: list[object],
    now: datetime,
) -> bool:
    facts_changed = False
    existing_tools = {
        row.tool_key: row
        for row in session.exec(
            select(PrinterTool).where(
                PrinterTool.printer_id == printer_id,
                PrinterTool.source == source,
            )
        ).all()
    }
    seen_tools: set[str] = set()
    for item in tools:
        if not isinstance(item, dict):
            continue
        tool_key = str(item.get("tool_key") or "").strip()
        if not tool_key:
            continue
        seen_tools.add(tool_key)
        previous_tool = existing_tools.get(tool_key)
        tool = previous_tool or PrinterTool(
            printer_id=printer_id,
            tool_key=tool_key,
            label=str(item.get("label") or tool_key),
            source=source,
        )
        raw_nozzle = item.get("nozzle_diameter_mm")
        tool.label = str(item.get("label") or tool_key)
        tool.nozzle_diameter_mm = (
            float(raw_nozzle)
            if isinstance(raw_nozzle, (int, float))
            and not isinstance(raw_nozzle, bool)
            and raw_nozzle > 0
            else None
        )
        if (
            previous_tool is None
            or tool.observed_at is None
            or session.is_modified(tool, include_collections=False)
        ):
            facts_changed = True
        tool.observed_at = now
        tool.updated_at = now
        session.add(tool)
    for tool_key, tool in existing_tools.items():
        if tool_key not in seen_tools:
            facts_changed = True
            session.delete(tool)
    return facts_changed
