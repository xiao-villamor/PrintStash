"""Classify provider evidence without inferring a cause from free-form notes."""

import re
from collections.abc import Mapping

from sqlalchemy import delete
from sqlmodel import Session, col

from app.db.models import FailureCategory, PrinterProvider, PrintFailure

# The provider reports these Bambu Studio print_error codes as decimal integers.
_BAMBU_RUNOUT = frozenset(
    (bank + slot) << 16 | 0x8011 for bank in (0x0700, 0x1800) for slot in range(8)
)
_KLIPPER_HEATER_FAULT = re.compile(r"Heater [a-zA-Z0-9_]+ not heating at expected rate")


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
        ):
            return FailureCategory.FIRMWARE_ERROR
    return FailureCategory.UNKNOWN


def set_failure_category(
    session: Session, job_id: int, category: FailureCategory
) -> None:
    session.merge(PrintFailure(job_id=job_id, category=category))


def clear_failure_category(session: Session, job_id: int) -> None:
    session.execute(delete(PrintFailure).where(col(PrintFailure.job_id) == job_id))
