"""Read what a Bambu printer answered to a command, and what it did not say."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from enum import Enum, StrEnum
from typing import Any

from .bambu_device import DeveloperMode, developer_mode
from .models import ProviderError

IDLE_STATES = frozenset({"idle", "finish", "failed"})
ACTIVE_STATES = frozenset({"prepare", "slicing", "running", "pause"})
COMMAND_OUTCOME_UNKNOWN = "bambu_command_outcome_unknown"
_UNSIGNED_COMMAND = "verify failed"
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


class Doubt(Enum):
    """What to say when a command cannot be sent or settled safely.

    The first code means it was never sent. The second means it was sent once
    and may have been carried out, so it is not sent again.
    """

    START = ("feed_state_unknown", "dispatch_outcome_unknown")
    CONTROL = ("bambu_state_unknown", COMMAND_OUTCOME_UNKNOWN)

    def state(self) -> ProviderError:
        return ProviderError(self.value[0], code=self.value[0])

    def outcome(self) -> ProviderError:
        return ProviderError(self.value[1], code=self.value[1])


def _refused(refusal: CommandRefusal) -> ProviderError:
    return ProviderError(refusal.value, code=refusal.value)


def require_unsigned_commands(mode: object) -> None:
    """Refuse a start that a printer without Developer Mode would ignore."""
    if mode == DeveloperMode.OFF:
        raise _refused(CommandRefusal.UNAUTHORIZED)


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


class Answers:
    """Which messages answer one command.

    With ``proven``, only a refusal is believed. Success takes a report that shows it.
    """

    def __init__(
        self,
        payload: Mapping[str, dict[str, Any]],
        proven: Callable[[dict[str, Any]], bool] | None,
    ) -> None:
        [(self._root, self._request)] = payload.items()
        self._proven = proven

    def acknowledges(self, body: Mapping[str, Any]) -> bool:
        report = body.get(self._root)
        return (
            isinstance(report, dict)
            and report.get("command") == self._request["command"]
            and str(report.get("sequence_id", "")) == self._request["sequence_id"]
        )

    def accepts(self, body: Mapping[str, Any]) -> bool:
        answered = self.acknowledges(body) and "result" in body[self._root]
        if self._proven is None:
            return answered
        if answered:
            return not self._succeeded(body[self._root])
        report = body.get("print")
        return isinstance(report, dict) and self._proven(report)

    def settled(self, body: Mapping[str, Any]) -> bool:
        """Whether the printer said it did it. Raises when it refused."""
        answer = body.get(self._root, {})
        if "result" not in answer:
            return False
        if not self._succeeded(answer):
            raise rejected_command(answer)
        return True

    @staticmethod
    def _succeeded(answer: Mapping[str, Any]) -> bool:
        return str(answer["result"]).lower() == "success"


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
    if named and _state(after) in ACTIVE_STATES:
        return
    unchanged = all(before.get(field) == after.get(field) for field in _RUN_FIELDS)
    if named or not unchanged or _state(after) not in IDLE_STATES:
        raise ProviderError("dispatch_outcome_unknown", code="dispatch_outcome_unknown")
    raise _refused(
        CommandRefusal.UNAUTHORIZED
        if developer_mode(after) is DeveloperMode.OFF
        else CommandRefusal.NOT_ACCEPTED
    )
