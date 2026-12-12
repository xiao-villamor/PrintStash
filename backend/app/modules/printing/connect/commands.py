"""Translate approved device operations to the local gateway protocol."""

from typing import Any

from printstash_core.printers.bambu_feeds import ProjectFeeds, feed_address

from app.modules.printing.connect import transport


def feed_mapping(feeds: ProjectFeeds | None) -> list[dict[str, Any]] | None:
    if feeds is None or not feeds.assignments:
        return None
    count = feeds.project_filament_count
    if not count or count > 256:
        raise transport.failure("feed_mapping_unsupported")
    mapping: list[dict[str, Any]] = [
        {"slot": -1, "material": "", "color": ""} for _ in range(count)
    ]
    for assignment in feeds.assignments:
        unit, slot = feed_address(assignment.slot_key)
        if not 0 <= assignment.filament_index < count:
            raise transport.failure("feed_mapping_unsupported")
        mapping[assignment.filament_index] = {
            "slot": 255 if unit == 255 else unit * 4 + slot,
            "material": assignment.material,
            "color": assignment.color,
        }
    return mapping


# Agent snapshots are untrusted. In particular, PrinterHub also consumes
# local provider capture paths, credentials and spool metadata. A remote
# observation must never opt in to those operations.
_TELEMETRY = {
    "print_stats": {
        "state",
        "filename",
        "total_duration",
        "print_duration",
        "filament_used",
        "external_subtask_id",
        "external_task_id",
        "external_project_id",
        "external_gcode_file",
        "external_plate_index",
        "external_current_layer",
        "external_total_layers",
        "remaining_minutes",
        "external_nozzle_diameter",
    },
    "webhooks": {"state"},
    "virtual_sdcard": {"progress"},
    "heater_bed": {"temperature", "target"},
    "extruder": {"temperature", "target"},
    "temperature_sensor chamber": {"temperature"},
    "fan": {"speed"},
    "gcode_move": {"speed_factor"},
    "bambu_device": {"serial_prefix"},
}
_SLOT = {
    "slot_key",
    "label",
    "tool_key",
    "state",
    "material_type",
    "color_hex",
    "tray_uuid",
}


def _scalars(data: Any, keys: set[str]) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise transport.failure("connect_invalid_response")
    row = {}
    for key in keys & data.keys():
        value = data[key]
        if (
            value is None
            or (isinstance(value, str) and len(value) <= 512)
            or (type(value) in (float, int) and -1e20 < value < 1e20)
        ):
            row[key] = value
        else:
            raise transport.failure("connect_invalid_response")
    return row


def telemetry(snapshot: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {
        group: _scalars(snapshot[group], fields)
        for group, fields in _TELEMETRY.items()
        if group in snapshot
    }
    if clean.get("print_stats", {}).get("state") not in {
        "standby",
        "ready",
        "idle",
        "paused",
        "printing",
        "cancelled",
        "complete",
        "error",
    }:
        raise transport.failure("connect_invalid_response")
    if "material_slots" in snapshot:
        slots = snapshot["material_slots"]
        if not isinstance(slots, list) or len(slots) > 17:
            raise transport.failure("connect_invalid_response")
        clean["material_slots"] = [_scalars(slot, _SLOT) for slot in slots]
    return clean
