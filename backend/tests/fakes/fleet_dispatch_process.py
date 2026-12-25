"""One fleet dispatch in a process of its own, for a parent that kills it.

The vault and its emulated printer belong to the parent. This process claims the
next queued job, uploads it and starts it with the shipped provider client. The
parent holds the emulator's reply and sends SIGKILL, so no handler, rollback or
shutdown hook runs here.
"""

from __future__ import annotations

import asyncio
import os
from functools import partial

from sqlmodel import Session

from app.core.config import settings
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import (
    build_provider_registry,
    get_provider_client,
)
from app.modules.storage.storage_backend.local import LocalStorageBackend
from app.modules.storage.storage_backend.runtime import bind_backend
from tests.paths import BACKEND_DIR


def environment_for(session: Session) -> dict[str, str]:
    """Point the child process at the parent's vault."""
    return {
        **os.environ,
        "PYTHONPATH": str(BACKEND_DIR),
        "VAULT_DB_URL": session.get_bind().engine.url.render_as_string(False),
        "VAULT_SECRETS_KEY": settings.secrets_key,
        "VAULT_STORAGE_IDENTITY": settings.storage_identity,
        "VAULT_DATA_DIR": str(settings.data_dir),
        "VAULT_THUMB_DIR": str(settings.thumb_dir),
        "VAULT_STAGING_DIR": str(settings.staging_dir),
    }


if __name__ == "__main__":
    bind_backend(LocalStorageBackend())
    asyncio.run(
        dispatch_next(partial(get_provider_client, registry=build_provider_registry()))
    )
