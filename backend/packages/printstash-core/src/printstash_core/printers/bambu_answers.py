"""Read what a Bambu printer answered to a command, and what it did not say."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from .bambu_feeds import hex_bits
from .models import ProviderError

IDLE_STATES = frozenset({"idle", "finish", "failed"})
_ACTIVE_STATES = frozenset({"prepare", "slicing", "running", "pause"})
COMMAND_OUTCOME_UNKNOWN = "bambu_command_outcome_unknown"
_UNSIGNED_COMMAND = "verify failed"
_SIGNATURE_REQUIRED = 0x20000000
_RUN_FIELDS = (
    "gcode_state",
    "subtask_id",
    "task_id",
    "project_id",
    "gcode_file",
    "subtask_name",
    "gcode_start_time",
)


class CommandRefusal(StrEnum):
    """The printer certainly did not act on a command."""

    UNAUTHORIZED = "bambu_commands_unauthorized"
    NOT_ACCEPTED = "bambu_command_not_accepted"


def _refused(refusal: CommandRefusal) -> ProviderError:
    return ProviderError(refusal.value, code=refusal.value)


def _requires_signature(report: Mapping[str, Any]) -> bool:
    return bool((hex_bits(report.get("fun")) or 0) & _SIGNATURE_REQUIRED)


def _state(report: Mapping[str, Any]) -> str:
    return str(report.get("gcode_state") or "").lower()


def rejected_command(answer: Mapping[str, Any]) -> ProviderError:
    reason = str(answer.get("reason") or "unknown reason")
    if _UNSIGNED_COMMAND in reason.lower():
        return _refused(CommandRefusal.UNAUTHORIZED)
    return ProviderError(
        f"bambu command rejected by printer: {reason}",
        code="provider_command_rejected",
    )


def unanswered_command() -> ProviderError:
    """A sent command without a result may or may not have been carried out."""
    return ProviderError(COMMAND_OUTCOME_UNKNOWN, code=COMMAND_OUTCOME_UNKNOWN)


def settle_unanswered_start(
    before: Mapping[str, Any], after: Mapping[str, Any], subtask_id: str | None
) -> None:
    """Decide a start whose acknowledgement carried no result.

    Returns when the printer is running this start. Raises a refusal only when
    the printer still shows the idle run it had before the command.
    """
    named = subtask_id is not None and subtask_id in {
        str(after.get("subtask_id")),
        str(after.get("task_id")),
    }
    if named and _state(after) in _ACTIVE_STATES:
        return
    unchanged = all(before.get(field) == after.get(field) for field in _RUN_FIELDS)
    if named or not unchanged or _state(after) not in IDLE_STATES:
        raise ProviderError("dispatch_outcome_unknown", code="dispatch_outcome_unknown")
    raise _refused(
        CommandRefusal.UNAUTHORIZED
        if _requires_signature(after)
        else CommandRefusal.NOT_ACCEPTED
    )
