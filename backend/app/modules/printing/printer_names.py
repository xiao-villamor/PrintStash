"""Compare the machine a G-code was sliced for with a saved printer.

Slicers and printers name the same machine differently: Bambu Studio stores a
part code in the archive, and vendors are written with or without their brand.
Two names match only when they denote the same machine after removing that
spelling difference; nothing is inferred from similar names.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cached_property

from printstash_core.printers.bambu_families import family_named_by
from sqlmodel import Session, col, select

from app.db.models import Printer, PrinterProfile
from app.db.scopes import live
from app.modules.printing.printer_provider import detect_printer_model

_BRANDS = ("original prusa ", "prusa ", "bambu lab ")


class MachineFit(StrEnum):
    SAME = "same"
    """The G-code names this printer."""
    UNKNOWN = "unknown"
    """It names no machine, or one that no printer here goes by."""
    OTHER = "other"
    """It names another printer of this installation."""


def machine_key(name: str) -> str:
    """The spelling-independent name, or an empty string for a blank one."""
    key = " ".join(name.casefold().split())
    if (family := family_named_by(key)) is not None:
        return family.model.casefold()
    for brand in _BRANDS:
        if key.startswith(brand):
            return key.removeprefix(brand)
    return key


def machine_keys(printer: Printer, profile: PrinterProfile | None) -> frozenset[str]:
    """Every name this printer is known by. The user's own name replaces a guess."""
    names = (
        printer.model_name or detect_printer_model(printer),
        profile.printer_model if profile is not None else None,
    )
    return frozenset(key for name in names if name and (key := machine_key(name)))


def machine_label(name: str | None) -> str | None:
    """The name a person knows the machine by. A slicer may store a part code."""
    if name is None or not (key := " ".join(name.split())):
        return None
    family = family_named_by(key.casefold())
    return key if family is None else family.name


def machine_fit(
    sliced_for: str | None, own: frozenset[str], others: frozenset[str]
) -> MachineFit:
    """Compare a G-code's machine with the names of one printer and of the rest."""
    key = machine_key(sliced_for or "")
    if not key:
        return MachineFit.UNKNOWN
    if key in own:
        return MachineFit.SAME
    return MachineFit.OTHER if key in others else MachineFit.UNKNOWN


@dataclass(frozen=True)
class FleetMachines:
    """The names every live printer of this installation goes by."""

    by_printer: Mapping[int, frozenset[str]] = field(default_factory=dict)

    @classmethod
    def read(cls, session: Session) -> FleetMachines:
        rows = session.exec(
            select(Printer, PrinterProfile)
            .outerjoin(
                PrinterProfile, col(PrinterProfile.id) == col(Printer.cost_profile_id)
            )
            .where(live(Printer))
        )
        return cls(
            {
                printer.id: machine_keys(printer, profile)
                for printer, profile in rows
                if printer.id is not None
            }
        )

    @cached_property
    def _all(self) -> frozenset[str]:
        return frozenset().union(*self.by_printer.values())

    def own(self, printer_id: int) -> frozenset[str]:
        return self.by_printer.get(printer_id, frozenset())

    def others(self, printer_id: int) -> frozenset[str]:
        """Names only another printer goes by."""
        return self._all - self.own(printer_id)

    def fit(self, sliced_for: str | None, printer_id: int) -> MachineFit:
        return machine_fit(sliced_for, self.own(printer_id), self._all)
