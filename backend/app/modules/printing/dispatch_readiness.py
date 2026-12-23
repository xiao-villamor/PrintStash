"""Whether a printer may receive a file or start one, whoever asks.

Direct sends, files already on the printer and queued jobs all decide here, so
no way of starting a print can replace the one the printer already has.
"""

from enum import StrEnum
from typing import Protocol

from printstash_core.printers import LastRun, ProviderCapabilities, ProviderError

from app.modules.printing.printer_provider import (
    StatusClient,
    query_dispatch_snapshot,
)
from app.modules.printing.start_evidence import observe_last_run, run_shown_by

PRINTER_BUSY = "printer_busy"
PRINTER_NOT_READY = "printer_not_ready"


class _DispatchableState(StrEnum):
    STANDBY = "standby"
    READY = "ready"
    IDLE = "idle"
    COMPLETE = "complete"
    CANCELLED = "cancelled"
    ERROR = "error"


class _OccupiedState(StrEnum):
    PRINTING = "printing"
    PAUSED = "paused"


class ReadinessClient(StatusClient, Protocol):
    """A provider that says what it requires and answers a status request."""

    capabilities: ProviderCapabilities


class StartRefused(ProviderError):
    """The printer answered, and what it said does not allow a start."""

    def __init__(self, code: str) -> None:
        super().__init__(code, code=code)


async def require_ready_to_start(provider: ReadinessClient) -> LastRun | None:
    """Ask the printer once, as close to the start command as the caller can.

    Returns the run the printer showed, which later tells the new run from it.
    ``None`` means a printer that did not answer. Providers that do not require
    readiness still receive that start (``docs/provider-support.md``); for the
    others a failed question is the caller's transport error.
    """
    if not provider.capabilities.requires_ready_before_send:
        last_run = await observe_last_run(provider)
        if last_run is None:
            return None
    else:
        snapshot = await query_dispatch_snapshot(provider)
        if snapshot is None:
            raise StartRefused(PRINTER_NOT_READY)
        last_run = run_shown_by(snapshot)
    if last_run.state in _OccupiedState:
        raise StartRefused(PRINTER_BUSY)
    if last_run.state not in _DispatchableState:
        raise StartRefused(PRINTER_NOT_READY)
    return last_run


async def require_ready_to_send(
    provider: ReadinessClient, *, starting: bool
) -> LastRun | None:
    """Refuse before the file is transferred.

    A provider that requires readiness is asked for every transfer, and checks
    again inside its own start command, so its answer is returned for the start.
    The others are asked only when a start follows. A transfer can take minutes,
    so ``None`` leaves the start to ask again.
    """
    if provider.capabilities.requires_ready_before_send:
        return await require_ready_to_start(provider)
    if starting:
        await require_ready_to_start(provider)
    return None
