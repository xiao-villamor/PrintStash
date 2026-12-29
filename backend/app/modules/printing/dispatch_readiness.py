"""Whether a printer may receive a file or start one, whoever asks.

Direct sends, files already on the printer and queued jobs all decide here, so
no way of starting a print can replace the one the printer already has.
"""

from collections.abc import Mapping
from enum import StrEnum
from typing import Protocol

from printstash_core.printers import (
    FileRefusal,
    LastRun,
    ProviderCapabilities,
    ProviderError,
    StartRefusal,
)
from printstash_core.printers.bambu_answers import (
    CommandRefusal,
    require_unsigned_commands,
)
from printstash_core.printers.bambu_start_options import START_OPTION_UNSUPPORTED
from printstash_core.printers.models import FEED_MAPPING_UNSUPPORTED

from app.modules.printing.native_dispatch import DISPATCH_NOT_ALLOWED
from app.modules.printing.printer_provider import (
    StatusClient,
    query_dispatch_snapshot,
)
from app.modules.printing.start_evidence import observe_last_run, run_shown_by

REFUSED_BY_THE_PRINTER = "provider_command_rejected"
_PRINTER_UNAVAILABLE = ("printer_unavailable", "default_printer_unavailable")


class _DispatchableState(StrEnum):
    STANDBY = "standby"
    READY = "ready"
    IDLE = "idle"
    COMPLETE = "complete"
    CANCELLED = "cancelled"
    ERROR = "error"


class _OccupiedState(StrEnum):
    """A print is under way, or may be: the printer waits for a person or prepares."""

    PRINTING = "printing"
    PAUSED = "paused"
    CANCELLING = "cancelling"
    ATTENTION = "attention"
    BUSY = "busy"


class ReadinessClient(StatusClient, Protocol):
    """A provider that says what it requires and answers a status request."""

    capabilities: ProviderCapabilities


class StartRefused(ProviderError):
    """Nothing was started, because of what the printer said or did not say."""

    def __init__(self, reason: StartRefusal, *, code: str | None = None) -> None:
        super().__init__(code or reason.value, code=code or reason.value)
        self.reason = reason


class UnreadableAnswer(StartRefused):
    """The printer answered the question with something no provider expects."""

    def __init__(self) -> None:
        super().__init__(StartRefusal.NO_ANSWER, code="provider_error")


def refusal_in(error: Exception) -> StartRefusal | None:
    """Why this start was refused, or None for any other failure."""
    if isinstance(error, StartRefused):
        return error.reason
    code = error.code if isinstance(error, ProviderError) else None
    return StartRefusal(code) if code in StartRefusal else None


def reason_to_wait(blocked: str | None, refusal: str | None) -> str | None:
    """Say what the printer answered instead of only that it is unavailable."""
    return refusal if refusal and blocked in _PRINTER_UNAVAILABLE else blocked


def proves_no_start(code: str) -> bool:
    """Whether a failed start with this code certainly began no print."""
    return (
        code
        in {
            DISPATCH_NOT_ALLOWED,
            REFUSED_BY_THE_PRINTER,
            "provider_storage_changed",
            START_OPTION_UNSUPPORTED,
            FEED_MAPPING_UNSUPPORTED,
        }
        or code in StartRefusal
        or code in FileRefusal
        or code in CommandRefusal
    )


async def _current_run(provider: ReadinessClient, *, starting: bool) -> LastRun | None:
    if not provider.capabilities.requires_ready_before_send:
        return await observe_last_run(provider)
    snapshot = await query_dispatch_snapshot(provider)
    if snapshot is None:
        raise StartRefused(StartRefusal.NOT_READY)
    device = snapshot.extra.get("device")
    if starting and isinstance(device, Mapping):
        require_unsigned_commands(device.get("developer_mode"))
    return run_shown_by(snapshot)


async def require_ready_to_start(
    provider: ReadinessClient, *, starting: bool = True
) -> LastRun | None:
    """Ask the printer once, as close to the start command as the caller can.

    Returns the run the printer showed, which later tells the new run from it.
    ``None`` means a printer that did not answer and that refuses a start over a
    print by itself, so it still receives this one. Where PrintStash is the only
    guard, no answer refuses the start (``docs/provider-support.md``).
    """
    try:
        last_run = await _current_run(provider, starting=starting)
    except ProviderError:
        raise
    except Exception as exc:
        raise UnreadableAnswer() from exc
    if last_run is None:
        if provider.capabilities.refuses_start_over_print:
            return None
        raise StartRefused(StartRefusal.NO_ANSWER)
    if last_run.state in _OccupiedState:
        raise StartRefused(StartRefusal.BUSY)
    if last_run.state not in _DispatchableState:
        raise StartRefused(StartRefusal.NOT_READY)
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
        return await require_ready_to_start(provider, starting=starting)
    if starting:
        await require_ready_to_start(provider)
    return None
