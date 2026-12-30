"""What the maker of a printer means by the error it gave a print."""

from __future__ import annotations

from dataclasses import dataclass

from printstash_core.printers import bambu_faults, elegoo_faults
from printstash_core.printers.faults import FaultCause, FaultPart

from app.db.models import Printer, PrinterProvider, PrintJob


@dataclass(frozen=True, slots=True)
class StoppingFault:
    """A code as its maker writes it, with what is known about it."""

    code: str
    part: FaultPart | None = None
    cause: FaultCause | None = None


def stopping_fault(printer: Printer | None, error: object) -> StoppingFault | None:
    """The fault behind a print's ``error``, or None when it is no code."""
    if printer is None:
        return None
    if printer.provider is PrinterProvider.BAMBU_LAN:
        found = bambu_faults.stopping_fault(error)
        return found and StoppingFault(
            found[0], bambu_faults.stopping_part(error), found[1]
        )
    if printer.provider is PrinterProvider.ELEGOO_CENTAURI:
        carbon_2 = printer.provider_variant == "elegoo_centauri_carbon_2"
        found = elegoo_faults.stopping_fault(error, carbon_2=carbon_2)
        return found and StoppingFault(found[0], cause=found[1])
    return None


def recorded_fault(printer: Printer | None, job: PrintJob) -> StoppingFault | None:
    """The fault a job ended with. What a person wrote is never read as a code."""
    return None if job.source == "manual" else stopping_fault(printer, job.error)
