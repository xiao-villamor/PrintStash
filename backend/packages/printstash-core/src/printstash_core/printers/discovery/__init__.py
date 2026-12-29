"""Find printers on the local network without credentials or commands.

This package exports only its vocabulary. ``bambu``, ``elegoo``, ``mdns`` and ``probe``
open sockets and load their transports, so whoever searches imports them itself.
"""

from .models import DiscoveryMethod, PrinterSighting, Report
from .ranges import (
    LanRangeError,
    RangeProblem,
    is_private_host,
    parse_lan_range,
    range_around,
    range_hosts,
)

__all__ = [
    "DiscoveryMethod",
    "LanRangeError",
    "PrinterSighting",
    "RangeProblem",
    "Report",
    "is_private_host",
    "parse_lan_range",
    "range_around",
    "range_hosts",
]
