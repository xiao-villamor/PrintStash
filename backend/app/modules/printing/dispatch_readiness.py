"""Readiness for a pending printer command, independent of file authorization."""

from enum import StrEnum

from printstash_core.printers import PrinterSnapshot

from app.modules.printing.printer_provider import (
    PrinterProviderClient,
    query_dispatch_snapshot,
)


class _DispatchableState(StrEnum):
    STANDBY = "standby"
    READY = "ready"
    IDLE = "idle"
    COMPLETE = "complete"
    CANCELLED = "cancelled"
    # Preserve the existing dispatch policy. The hub's broader terminal set
    # also includes "failed", which does not authorize a new command.
    ERROR = "error"


def _allows_dispatch(snapshot: PrinterSnapshot) -> bool:
    state = snapshot.state
    return state is not None and state.lower() in _DispatchableState


async def is_ready_for_dispatch(provider: PrinterProviderClient) -> bool:
    """Leave transport failures to the caller's HTTP or queue error contract."""
    if not provider.capabilities.requires_ready_before_send:
        return True
    snapshot = await query_dispatch_snapshot(provider)
    return snapshot is not None and _allows_dispatch(snapshot)
