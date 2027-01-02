"""Classify provider evidence without inferring a cause from free-form notes."""

import re
from collections.abc import Mapping

from sqlalchemy import delete
from sqlmodel import Session, col

from app.db.models import FailureCategory, PrinterProvider, PrintFailure
from app.db.models.types import PRINT_END_UNEXPLAINED
from app.modules.printing.printer_reports import reported_text

# The provider reports these Bambu Studio print_error codes as decimal integers.
_BAMBU_RUNOUT = frozenset(
    (bank + slot) << 16 | 0x8011 for bank in (0x0700, 0x1800) for slot in range(8)
)
_KLIPPER_HEATER_FAULT = re.compile(r"Heater [a-zA-Z0-9_]+ not heating at expected rate")
_KLIPPER_MCU_FAULT = re.compile(
    r"(?:Previous )?MCU '[^']+' shutdown: (?!Command request).+"
    r"|Lost communication with MCU '[^']+'"
)


def reported_error(
    provider: PrinterProvider | None, print_stats: Mapping[str, object]
) -> str | None:
    """What a printer said of a print it reports as failed.

    Bambu has no state of its own for a cancelled print, so its failed state
    without a code only says that the print is over.
    """
    message = reported_text(print_stats.get("message"))
    if message is None and provider is PrinterProvider.BAMBU_LAN:
        return PRINT_END_UNEXPLAINED
    return message


def from_provider(
    provider: PrinterProvider | None, print_stats: Mapping[str, object]
) -> FailureCategory:
    evidence = print_stats.get("message")
    if provider is PrinterProvider.BAMBU_LAN:
        if type(evidence) is int and evidence in _BAMBU_RUNOUT:
            return FailureCategory.FILAMENT_RUNOUT
    if provider is PrinterProvider.MOONRAKER and isinstance(evidence, str):
        lines = evidence.strip().splitlines()
        if lines and (
            lines[0].lower() == "thermal runaway"
            or _KLIPPER_HEATER_FAULT.fullmatch(lines[0])
            or _KLIPPER_MCU_FAULT.fullmatch(lines[0])
        ):
            return FailureCategory.FIRMWARE_ERROR
    return FailureCategory.UNKNOWN


# Moonraker history statuses that name why a run stopped. ``server_exit`` only
# says Moonraker stopped while Klipper may have kept printing, so it names no
# cause; ``interrupted`` is a run Moonraker found unfinished when it started
# again, which its documentation attributes to a lost host or power.
_MOONRAKER_HISTORY_STATUS = {
    "klippy_shutdown": FailureCategory.FIRMWARE_ERROR,
    "klippy_disconnect": FailureCategory.FIRMWARE_ERROR,
    "interrupted": FailureCategory.POWER_LOSS,
}


def from_history_status(
    provider: PrinterProvider | None, status: str
) -> FailureCategory:
    """The cause a printer's history states for a failed run, if any."""
    if provider is PrinterProvider.MOONRAKER:
        return _MOONRAKER_HISTORY_STATUS.get(status, FailureCategory.UNKNOWN)
    return FailureCategory.UNKNOWN


_UNEXPLAINED_HISTORY = frozenset(
    {
        (PrinterProvider.MOONRAKER, "server_exit"),
        (PrinterProvider.OCTOPRINT, "failure"),
        (PrinterProvider.CREALITY_LAN, "0"),
    }
)


def history_error(provider: PrinterProvider | None, status: str) -> str | None:
    """The error of a run whose history does not say how the print itself ended.

    OctoPrint and Creality write one ending for a cancelled and a failed print.
    """
    unexplained = (provider, status) in _UNEXPLAINED_HISTORY
    return PRINT_END_UNEXPLAINED if unexplained else None


def set_failure_category(
    session: Session, job_id: int, category: FailureCategory
) -> None:
    session.merge(PrintFailure(job_id=job_id, category=category))


def clear_failure_category(session: Session, job_id: int) -> None:
    session.execute(delete(PrintFailure).where(col(PrintFailure.job_id) == job_id))
