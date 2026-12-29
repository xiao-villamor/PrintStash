"""Skip one object of a running Klipper print, once and with proof."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from .models import MachineControlConflict, MachineControlError, PrintObjects
from .moonraker_errors import MoonrakerError
from .moonraker_objects import UnprovenSkips, skip_script

_UNPROVEN_SKIPS: dict[str, UnprovenSkips] = {}


class _CommandOutcomeUnknown(MoonrakerError):
    code = "printer_command_outcome_unknown"

    def __init__(self) -> None:
        super().__init__(self.code)


async def skip_object(
    base_url: str,
    name: str,
    filename: str,
    started_at: datetime | None,
    *,
    read: Callable[[], Awaitable[PrintObjects]],
    send: Callable[[str], Awaitable[object]],
    logger: logging.Logger,
) -> dict[str, Any]:
    """Leave out one object of one run of ``filename``, which is final.

    Klipper neither checks the name nor keeps one object for itself, so both
    are decided here, on a new reading and on the skips it does not show yet.
    Only the reading that follows proves the skip, whatever the command answered.
    The caller holds the printer's command lock.
    """
    shown = await read()
    if not shown.is_run(filename, started_at):
        raise MachineControlError(MachineControlConflict.PRINT_CHANGED)
    wanted = shown.named(name)
    if wanted is None:
        raise MachineControlError(MachineControlConflict.OBJECT_NOT_FOUND)
    if wanted.skipped:
        return {"result": "ok"}
    if shown.left == 1:
        raise MachineControlError(MachineControlConflict.LAST_OBJECT)
    unproven = _unproven_skips(base_url, shown) | {name}
    if shown.left <= len(unproven):
        raise MachineControlError(MachineControlConflict.SKIP_UNPROVEN)
    script = skip_script(name)
    if script is None:
        raise MachineControlError(MachineControlConflict.OBJECT_NAME_UNSAFE)
    _UNPROVEN_SKIPS[base_url] = UnprovenSkips(
        shown.filename, shown.started_at, unproven
    )
    try:
        await send(script)
    except MoonrakerError as exc:
        logger.info("moonraker skip object unanswered: %s", exc)
    try:
        proof = await read()
    except (MoonrakerError, MachineControlError) as exc:
        raise _CommandOutcomeUnknown() from exc
    after = proof.named(name)
    if after is None or not after.skipped:
        raise _CommandOutcomeUnknown()
    _unproven_skips(base_url, proof)
    return {"result": "ok"}


def _unproven_skips(base_url: str, shown: PrintObjects) -> frozenset[str]:
    """The names sent and not shown as skipped, kept only while there are any."""
    kept = _UNPROVEN_SKIPS.get(base_url)
    names = frozenset() if kept is None else kept.within(shown)
    if not names:
        _UNPROVEN_SKIPS.pop(base_url, None)
    return names
