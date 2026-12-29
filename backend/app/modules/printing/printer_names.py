"""Compare the machine a G-code was sliced for with a saved printer.

Slicers and printers name the same machine differently: Bambu Studio stores a
part code in the archive, and vendors are written with or without their brand.
Two names match only when they denote the same machine after removing that
spelling difference; nothing is inferred from similar names.
"""

from __future__ import annotations

from app.db.models import Printer, PrinterProfile

_BRANDS = ("original prusa ", "prusa ", "bambu lab ")
_BAMBU_CODES = {
    "bl-p001": "x1 carbon",
    "bl-p002": "x1",
    "c11": "p1p",
    "c12": "p1s",
    "c13": "x1e",
    "n1": "a1 mini",
    "n2s": "a1",
}


def machine_key(name: str) -> str:
    """The spelling-independent name, or an empty string for a blank one."""
    key = " ".join(name.casefold().split())
    if key in _BAMBU_CODES:
        return _BAMBU_CODES[key]
    for brand in _BRANDS:
        if key.startswith(brand):
            return key.removeprefix(brand)
    return key


def machine_keys(printer: Printer, profile: PrinterProfile | None) -> frozenset[str]:
    """Every name this printer is known by. The user's own name replaces a guess."""
    names = (
        printer.model_name or printer.detected_model,
        profile.printer_model if profile is not None else None,
    )
    return frozenset(key for name in names if name and (key := machine_key(name)))
