"""Commands to a Bambu printer, each decided on a report it has just sent."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from .bambu_answers import ACTIVE_STATES, IDLE_STATES, Doubt
from .bambu_device import (
    LIGHT_NODES,
    SPEED_LEVELS,
    DeveloperMode,
    developer_mode,
    reported_lights,
    speed_profile,
)
from .models import PrinterLight, ProviderError, SpeedProfile

_LEVELS = MappingProxyType({profile: level for level, profile in SPEED_LEVELS.items()})


class ControlRefusal(StrEnum):
    """Why a command was not sent. Each one proves the printer never got it."""

    STATE_UNKNOWN = "bambu_state_unknown"
    READ_ONLY = "bambu_developer_mode_off"
    NOT_PRINTING = "bambu_not_printing"
    PRINTING = "bambu_printing"
    NO_LIGHT = "bambu_light_not_reported"


def refuse(refusal: ControlRefusal) -> ProviderError:
    return ProviderError(refusal.value, code=refusal.value)


def _shows(report: Mapping[str, Any]) -> str:
    return str(report.get("gcode_state") or "").lower()


def _state(report: Mapping[str, Any]) -> str:
    state = _shows(report)
    if state not in ACTIVE_STATES | IDLE_STATES:
        raise refuse(ControlRefusal.STATE_UNKNOWN)
    return state


def require_control(report: Mapping[str, Any]) -> None:
    """Refuse a command to a printer that is read-only or in an unknown state.

    Older firmware does not report Developer Mode. It takes the command or
    refuses it itself.
    """
    _state(report)
    if developer_mode(report) is DeveloperMode.OFF:
        raise refuse(ControlRefusal.READ_ONLY)


def require_active(report: Mapping[str, Any]) -> None:
    require_control(report)
    if _state(report) not in ACTIVE_STATES:
        raise refuse(ControlRefusal.NOT_PRINTING)


def require_finished(report: Mapping[str, Any]) -> None:
    require_control(report)
    if _state(report) in ACTIVE_STATES:
        raise refuse(ControlRefusal.PRINTING)


@dataclass(frozen=True)
class Command:
    """One command, the report that allows it and the report that proves it.

    ``shown`` reads the asked value back. A printer that already shows it is
    sent nothing. An ``immediate`` one changes at once, so a report has to show it
    even after the printer says it did it. The others can take as long as a move.
    """

    payload: dict[str, Any]
    allowed: Callable[[Mapping[str, Any]], None]
    shown: Callable[[Mapping[str, Any]], bool]
    immediate: bool = False

    def wanted(self, report: Mapping[str, Any]) -> bool:
        """Whether to send it. Raises a refusal when the report forbids it."""
        self.allowed(report)
        return not self.shown(report)

    def settle(self, _before: Mapping[str, Any], after: Mapping[str, Any]) -> None:
        """Accept a command acknowledged without a result only once it shows."""
        if not self.shown(after):
            raise Doubt.CONTROL.outcome()


def light_command(sequence_id: str, light: PrinterLight, on: bool) -> Command:
    """Switch one light. Without Developer Mode the printer has the last word."""

    def allowed(report: Mapping[str, Any]) -> None:
        _state(report)
        if light not in reported_lights(report):
            raise refuse(ControlRefusal.NO_LIGHT)

    return Command(
        {
            "system": {
                "sequence_id": sequence_id,
                "command": "ledctrl",
                "led_node": LIGHT_NODES[light],
                "led_mode": "on" if on else "off",
                "led_on_time": 500,
                "led_off_time": 500,
                "loop_times": 0,
                "interval_time": 0,
            }
        },
        allowed,
        lambda report: reported_lights(report).get(light) is on,
        immediate=True,
    )


def _print_command(
    sequence_id: str,
    command: str,
    shown: Callable[[Mapping[str, Any]], bool],
    *,
    immediate: bool = False,
    **fields: str,
) -> Command:
    return Command(
        {"print": {"sequence_id": sequence_id, "command": command, **fields}},
        require_active,
        shown,
        immediate,
    )


def speed_command(sequence_id: str, profile: SpeedProfile) -> Command:
    return _print_command(
        sequence_id,
        "print_speed",
        lambda report: speed_profile(report) is profile,
        immediate=True,
        param=str(_LEVELS[profile]),
    )


def pause_command(sequence_id: str) -> Command:
    return _print_command(
        sequence_id, "pause", lambda report: _shows(report) == "pause"
    )


def resume_command(sequence_id: str) -> Command:
    return _print_command(
        sequence_id, "resume", lambda report: _shows(report) == "running"
    )


def stop_command(sequence_id: str) -> Command:
    return _print_command(
        sequence_id, "stop", lambda report: _shows(report) in IDLE_STATES
    )
