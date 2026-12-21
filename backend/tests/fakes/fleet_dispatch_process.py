"""One fleet dispatch in a process of its own, for a parent that kills it.

The vault and its emulated printer belong to the parent. This process claims the
next queued job, uploads it and starts it with the shipped provider client. The
parent holds the emulator's reply and sends SIGKILL, so no handler, rollback or
shutdown hook runs here.
"""

from __future__ import annotations

import asyncio
from functools import partial

from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import (
    build_provider_registry,
    get_provider_client,
)
from app.modules.storage.storage_backend.local import LocalStorageBackend
from app.modules.storage.storage_backend.runtime import bind_backend

if __name__ == "__main__":
    bind_backend(LocalStorageBackend())
    asyncio.run(
        dispatch_next(partial(get_provider_client, registry=build_provider_registry()))
    )
