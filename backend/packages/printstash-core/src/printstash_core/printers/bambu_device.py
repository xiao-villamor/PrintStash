"""Read what a Bambu printer says about itself: firmware, signal and access."""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType

from .bambu_feeds import hex_bits
from .models import (
    PrinterLight,
    SpeedProfile,
    telemetry_counter,
    telemetry_number,
)

_FIRMWARE = re.compile(r"0\d(?:\.\d\d){3}")
_SIGNAL = re.compile(r"(-\d{1,3})\s*dBm")
_SIGNATURE_REQUIRED = 0x20000000
LIGHT_NODES = MappingProxyType(
    {
        PrinterLight.CHAMBER: "chamber_light",
        PrinterLight.CHAMBER_2: "chamber_light2",
    }
)
_LIGHT_MODES = MappingProxyType({"on": True, "off": False})
_PACKED_READING = 0xFFFF


class DeveloperMode(StrEnum):
    ON = "on"
    OFF = "off"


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


def reported_lights(report: Mapping[str, object]) -> dict[PrinterLight, bool]:
    """The lights the report shows on or off. It leaves out any it does not name."""
    listed = report.get("lights_report")
    modes = {
        light.get("node"): _LIGHT_MODES.get(str(light.get("mode")))
        for light in (listed if isinstance(listed, list) else ())
        if isinstance(light, dict) and isinstance(light.get("node"), str)
    }
    return {
        light: on
        for light, node in LIGHT_NODES.items()
        if (on := modes.get(node)) is not None
    }


def speed_profile(report: Mapping[str, object]) -> SpeedProfile | None:
    level = telemetry_counter(report.get("spd_lvl"))
    return None if level is None else SPEED_LEVELS.get(level)


def controlled_chamber_degrees(value: object) -> int | None:
    """The reading in a chamber control field, which can carry its target above it."""
    packed = telemetry_counter(value)
    return None if packed is None else packed & _PACKED_READING


def chamber_temperature(report: Mapping[str, object], *, sensor: bool) -> float | None:
    """The chamber in degrees Celsius, or None when the report measures none.

    Machines with chamber control report it apart. The older field is a constant
    on the models without a ``sensor``.
    """
    control: object = report
    for part in ("device", "ctc", "info"):
        control = control.get(part) if isinstance(control, Mapping) else None
    if isinstance(control, Mapping) and "temp" in control:
        reading: float | None = controlled_chamber_degrees(control["temp"])
    else:
        reading = telemetry_number(report.get("chamber_temper")) if sensor else None
    return reading if reading is not None and -30 <= reading <= 120 else None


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
    lights = reported_lights(report)
    if lights:
        device["lights"] = [
            {"light": light.value, "on": on} for light, on in lights.items()
        ]
    speed = speed_profile(report)
    if speed is not None:
        device["speed_profile"] = speed.value
    return {"device": device} if device else {}
