"""How long PrintStash may take to answer a control of a printer.

A reverse proxy that stops waiting answers in place of PrintStash, and then nobody
learns whether the printer took the command. So every control endpoint waits for the
printer through :func:`in_time`, whatever each provider allows for its own requests.
A start is not a control: its job records an unknown outcome and settles later.
``docs/provider-support.md`` promises the owner of a proxy the longer limit.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable

from printstash_core.printers import PrintCommandFailure, ProviderError

COMMAND_DEADLINE_S = 130.0


async def in_time[Receipt](command: Awaitable[Receipt]) -> Receipt:
    """The printer's answer to a command, or an unconfirmed command at the deadline."""
    limit = asyncio.timeout(COMMAND_DEADLINE_S)
    try:
        async with limit:
            return await command
    except TimeoutError as exc:
        if not limit.expired():
            raise
        raise ProviderError(
            PrintCommandFailure.UNCONFIRMED, code=PrintCommandFailure.UNCONFIRMED
        ) from exc
