"""Read what a Bambu printer says about itself: firmware, signal and access."""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum

from .bambu_feeds import hex_bits

_FIRMWARE = re.compile(r"0\d(?:\.\d\d){3}")
_SIGNAL = re.compile(r"(-\d{1,3})\s*dBm")
_SIGNATURE_REQUIRED = 0x20000000


class DeveloperMode(StrEnum):
    ON = "on"
    OFF = "off"


def firmware_version(value: object) -> str | None:
    """A Bambu version. Its leading zero keeps an address from passing for one."""
    return value if isinstance(value, str) and _FIRMWARE.fullmatch(value) else None


def signal_dbm(value: object) -> int | None:
    found = _SIGNAL.fullmatch(value) if isinstance(value, str) else None
    return None if found is None else int(found[1])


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


def reported_device(report: Mapping[str, object]) -> dict[str, object]:
    """The ``device`` section of a status report, or nothing."""
    device: dict[str, object] = {}
    signal = signal_dbm(report.get("wifi_signal"))
    if signal is not None:
        device["wifi_dbm"] = signal
    functions = hex_bits(report.get("fun"))
    if functions is not None:
        locked = bool(functions & _SIGNATURE_REQUIRED)
        device["developer_mode"] = (
            DeveloperMode.OFF if locked else DeveloperMode.ON
        ).value
    return {"device": device} if device else {}
