"""The address behind a printer's ``.local`` name, kept for a moment.

Printer clients poll every few seconds and each poll may open a connection, so an answer
is reused briefly. A missing answer is reused for less: a printer that has just been
switched on should not stay unreachable.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from time import monotonic

from app.modules.printing.discovery import network

_FOUND_SECONDS = 60.0
_MISSING_SECONDS = 15.0


@dataclass
class _Entry:
    asking: threading.Lock = field(default_factory=threading.Lock)
    host: str | None = None
    expires: float = 0.0


_entries: dict[str, _Entry] = {}


def find(name: str) -> str | None:
    """Return the private IPv4 address of ``name``, or ``None``. May block."""
    entry = _entries.setdefault(name.lower().rstrip("."), _Entry())
    with entry.asking:
        if monotonic() >= entry.expires:
            entry.host = network.current().find_host(name)
            kept = _MISSING_SECONDS if entry.host is None else _FOUND_SECONDS
            entry.expires = monotonic() + kept
        return entry.host


def forget() -> None:
    _entries.clear()
