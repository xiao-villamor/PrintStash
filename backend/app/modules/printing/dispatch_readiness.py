"""Readiness for a pending printer command, independent of file authorization."""

from dataclasses import dataclass
from enum import StrEnum

from printstash_core.printers import LastRun, PrinterSnapshot

from app.modules.printing.printer_provider import (
    PrinterProviderClient,
    query_dispatch_snapshot,
)
from app.modules.printing.start_evidence import run_shown_by


class _DispatchableState(StrEnum):
    STANDBY = "standby"
    READY = "ready"
    IDLE = "idle"
    COMPLETE = "complete"
    CANCELLED = "cancelled"
    ERROR = "error"


@dataclass(frozen=True)
class Readiness:
    ready: bool
    last_run: LastRun | None = None
    """The run the printer showed, when the check had to ask it."""


def _allows_dispatch(snapshot: PrinterSnapshot) -> bool:
    state = snapshot.state
    return state is not None and state.lower() in _DispatchableState


async def check_readiness(provider: PrinterProviderClient) -> Readiness:
    """Leave transport failures to the caller's HTTP or queue error contract."""
    if not provider.capabilities.requires_ready_before_send:
        return Readiness(ready=True)
    snapshot = await query_dispatch_snapshot(provider)
    if snapshot is None:
        return Readiness(ready=False)
    return Readiness(ready=_allows_dispatch(snapshot), last_run=run_shown_by(snapshot))
