"""Feed addresses and evidence for the single-nozzle Bambu LAN start protocol."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .bambu_families import AmsKind, family_of
from .bambu_start_options import StartOption
from .models import ProviderError, telemetry_counter

_UNREPORTED_AMS = 0
_AMS_UNITS = 4
_TRAYS_PER_UNIT = 4
_EXTERNAL_TRAY = 254
_AMS_ADDRESS = re.compile(r"ams:([0-3]):([0-3])")
_RGB = re.compile(r"[0-9A-F]{6}")


@dataclass(frozen=True)
class FeedAssignment:
    filament_index: int
    slot_key: str
    material: str
    color: str
    tray_uuid: str | None


@dataclass(frozen=True)
class ProjectFeeds:
    """What someone chose for one project: its feeds and the start options."""

    used_filament_count: int | None
    project_filament_count: int | None
    assignments: tuple[FeedAssignment, ...] = ()
    options: Mapping[StartOption, bool] = field(default_factory=dict)


def supported_printer(serial: str) -> bool:
    family = family_of(serial)
    return family is not None and family.assignable_ams is not None


def assignable_tray(key: str) -> bool:
    """Whether a filament can be given to this AMS tray, one of the usual units."""
    return _AMS_ADDRESS.fullmatch(key) is not None


def feed_address(key: str) -> tuple[int, int]:
    if key == "external":
        return 255, 0
    match = _AMS_ADDRESS.fullmatch(key)
    if match is None:
        raise ProviderError("feed_mapping_unsupported", code="feed_mapping_unsupported")
    return int(match[1]), int(match[2])


def hex_bits(value: object) -> int | None:
    try:
        if isinstance(value, str):
            return int(value, 16)
        if type(value) is int:
            return value
    except ValueError:
        pass
    return None


def tray_state(
    data: dict[str, Any], *, physically_present: bool | None = None
) -> dict[str, Any]:
    material = str(data.get("tray_type") or "").strip()[:128] or None
    rgb = str(data.get("tray_color") or "")[:6].upper()
    color = f"#{rgb}" if _RGB.fullmatch(rgb) else None
    empty = physically_present is False or data.get("state") in (8, "8")
    if not empty and physically_present is None:
        # Legacy full reports serialize empty trays with an explicit blank type.
        empty = (
            "tray_type" in data
            and not material
            and data.get("state") not in (9, 10, 11)
        )
    uuid = str(data.get("tray_uuid") or "").strip()[:128]
    tag = str(data.get("tag_uid") or "").strip()
    remain = data.get("remain")
    return {
        "state": "empty" if empty else "loaded" if material else "unknown",
        "material_type": None if empty else material,
        "color_hex": None if empty else color,
        "tray_uuid": uuid if uuid.replace("-", "").strip("0") and not empty else None,
        "tray_info_idx": str(data.get("tray_info_idx") or "")[:128] or None,
        "remain_percent": (
            remain
            if isinstance(remain, (int, float))
            and not isinstance(remain, bool)
            and 0 <= remain <= 100
            and tag.strip("0")
            and not empty
            else None
        ),
    }


def ams_units(report: dict[str, Any]) -> dict[str, dict[str, Any]] | None:
    root = report.get("ams")
    units = root.get("ams") if isinstance(root, dict) else None
    if not isinstance(units, list):
        return None
    if any(not isinstance(unit, dict) or "id" not in unit for unit in units):
        return None
    identified = {str(unit["id"]): unit for unit in units}
    return identified if len(identified) == len(units) else None


def active_feed(report: dict[str, Any]) -> str | None:
    """The feed a single-nozzle printer draws from, when its report names one.

    The AMS numbers its trays across units, four to a unit, and 254 is the
    external spool. A printer with nothing loaded reports 255.
    """
    root = report.get("ams")
    tray = telemetry_counter(root.get("tray_now")) if isinstance(root, dict) else None
    if tray == _EXTERNAL_TRAY:
        return "external"
    if tray is None or tray >= _AMS_UNITS * _TRAYS_PER_UNIT:
        return None
    unit, position = divmod(tray, _TRAYS_PER_UNIT)
    return f"ams:{unit}:{position}"


def _fail(code: str) -> None:
    raise ProviderError(code, code=code)


def firmware_choice(
    report: dict[str, Any], slots: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Let the printer choose the feed, from its AMS only when one is loaded."""
    payload: dict[str, Any] = {"ams_mapping2": []}
    if ams_units(report) is None:
        return payload
    trays = {slot["state"] for key, slot in slots.items() if key.startswith("ams:")}
    if "loaded" in trays:
        payload["use_ams"] = True
    elif "unknown" not in trays:
        payload["use_ams"] = False
    return payload


def project_feed_payload(
    serial: str,
    report: dict[str, Any],
    feeds: ProjectFeeds,
    slots: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate the fresh report and encode both generations of mapping fields."""
    units = ams_units(report)
    if not feeds.assignments and (feeds.used_filament_count == 1 or units == {}):
        return firmware_choice(report, slots), {}
    if (
        not supported_printer(serial)
        or "vir_slot" in report
        and "external:254" in slots
    ):
        _fail("feed_mapping_unsupported")
    if units is None and (feeds.assignments or feeds.used_filament_count != 1):
        _fail("feed_state_unknown")
    usual = {
        unit_id: unit
        for unit_id, unit in (units or {}).items()
        if unit_id in {"0", "1", "2", "3"}
    }
    for unit in usual.values():
        info = hex_bits(unit.get("info"))
        if info is not None and info & 0xF not in (_UNREPORTED_AMS, *AmsKind):
            _fail("feed_mapping_unsupported")
    if units and not usual and (feeds.used_filament_count or 0) > 1:
        _fail("feed_mapping_unsupported")

    if not feeds.assignments:
        if feeds.used_filament_count is None:
            _fail("feed_state_unknown")
        _fail("feed_assignment_required")
    count = feeds.project_filament_count
    if count is None or not 1 <= count <= 256:
        _fail("feed_state_unknown")
    assert count is not None
    # Some 01.10 firmware with two AMS units silently ignores short legacy
    # arrays. Padding their unused positions is safe across the slice.
    legacy = [-1] * max(count, 8 if len(usual) == 2 else count)
    structured = [{"ams_id": 255, "slot_id": 255} for _ in range(count)]
    replaced = {}
    seen = set()
    for assignment in feeds.assignments:
        index = assignment.filament_index
        if index in seen or not 0 <= index < count:
            _fail("feed_state_unknown")
        seen.add(index)
        unit, tray = feed_address(assignment.slot_key)
        if unit != 255 and str(unit) not in usual:
            _fail("feed_unit_missing")
        slot = slots.get(assignment.slot_key)
        if slot is None or slot["state"] == "unknown":
            _fail("feed_state_unknown")
        assert slot is not None
        if slot["state"] == "empty":
            _fail("feed_slot_empty")
        if (slot["material_type"] or "").casefold() != assignment.material.casefold():
            _fail("feed_material_changed")
        if not slot["color_hex"]:
            _fail("feed_state_unknown")
        if slot["color_hex"] != assignment.color:
            _fail("feed_color_changed")
        if (
            (uuid := slot.get("tray_uuid"))
            and assignment.tray_uuid
            and uuid != assignment.tray_uuid
        ):
            replaced[assignment.slot_key] = uuid
        structured[index] = {"ams_id": unit, "slot_id": tray}
        if unit != 255:
            legacy[index] = unit * 4 + tray
    return {
        "ams_mapping": legacy,
        "ams_mapping2": structured,
        "use_ams": any(value >= 0 for value in legacy),
    }, replaced
