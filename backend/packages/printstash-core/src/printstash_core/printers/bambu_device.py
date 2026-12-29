"""Read what a Bambu printer says about itself: firmware, signal and access."""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType

from .bambu_feeds import hex_bits
from .models import telemetry_counter

_FIRMWARE = re.compile(r"0\d(?:\.\d\d){3}")
_SIGNAL = re.compile(r"(-\d{1,3})\s*dBm")
_SIGNATURE_REQUIRED = 0x20000000
CHAMBER_LIGHT = "chamber_light"


class DeveloperMode(StrEnum):
    ON = "on"
    OFF = "off"


class SpeedProfile(StrEnum):
    SILENT = "silent"
    STANDARD = "standard"
    SPORT = "sport"
    LUDICROUS = "ludicrous"


SPEED_LEVELS = MappingProxyType(
    {
        1: SpeedProfile.SILENT,
        2: SpeedProfile.STANDARD,
        3: SpeedProfile.SPORT,
        4: SpeedProfile.LUDICROUS,
    }
)


def firmware_version(value: object) -> str | None:
    """A Bambu version. Its leading zero keeps an address from passing for one."""
    return value if isinstance(value, str) and _FIRMWARE.fullmatch(value) else None


def signal_dbm(value: object) -> int | None:
    found = _SIGNAL.fullmatch(value) if isinstance(value, str) else None
    return None if found is None else int(found[1])


def light_on(report: Mapping[str, object]) -> bool | None:
    """Whether the chamber light is on, or None when the report does not say."""
    lights = report.get("lights_report")
    for light in lights if isinstance(lights, list) else ():
        if isinstance(light, dict) and light.get("node") == CHAMBER_LIGHT:
            return {"on": True, "off": False}.get(str(light.get("mode")))
    return None


def speed_profile(report: Mapping[str, object]) -> SpeedProfile | None:
    level = telemetry_counter(report.get("spd_lvl"))
    return None if level is None else SPEED_LEVELS.get(level)


def version_request(sequence_id: str) -> dict[str, object]:
    """Ask for the firmware versions. The printer changes nothing."""
    return {"info": {"sequence_id": sequence_id, "command": "get_version"}}


def reported_firmware(body: Mapping[str, object]) -> dict[str, object]:
    """The ``device`` section of an answer to the version request, or nothing."""
    info = body.get("info")
    modules = info.get("module") if isinstance(info, dict) else None
    if not isinstance(modules, list):
        return {}
    for module in modules:
        if isinstance(module, dict) and module.get("name") == "ota":
            version = firmware_version(module.get("sw_ver"))
            return {} if version is None else {"device": {"firmware": version}}
    return {}


def developer_mode(report: Mapping[str, object]) -> DeveloperMode | None:
    """The mode the report shows, or None on firmware that does not say."""
    functions = hex_bits(report.get("fun"))
    if functions is None:
        return None
    locked = bool(functions & _SIGNATURE_REQUIRED)
    return DeveloperMode.OFF if locked else DeveloperMode.ON


def reported_device(report: Mapping[str, object]) -> dict[str, object]:
    """The ``device`` section of a status report, or nothing."""
    device: dict[str, object] = {}
    signal = signal_dbm(report.get("wifi_signal"))
    if signal is not None:
        device["wifi_dbm"] = signal
    mode = developer_mode(report)
    if mode is not None:
        device["developer_mode"] = mode.value
    light = light_on(report)
    if light is not None:
        device["light_on"] = light
    speed = speed_profile(report)
    if speed is not None:
        device["speed_profile"] = speed.value
    return {"device": device} if device else {}
