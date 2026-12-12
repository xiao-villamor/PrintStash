"""Coordinate short-lived resource ownership on the vault's existing volume."""

from __future__ import annotations

import fcntl
import os
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Iterator

from sqlalchemy.engine.url import make_url

from app.core.config import ProcessRole, settings


def shared_runtime() -> bool:
    """Only split deployments can guarantee shared bytes and concurrent SQL."""
    return (
        settings.shared_storage
        and settings.process_role is not ProcessRole.ALL
        and make_url(settings.db_url).get_backend_name() == "postgresql"
    )


def _lock_path() -> Path:
    url = make_url(settings.db_url)
    if url.get_backend_name() == "sqlite" and url.database not in (None, ":memory:"):
        return Path(str(url.database)).resolve().parent / ".printstash-api.lock"
    return Path(settings.staging_dir).resolve() / ".printstash-api.lock"


def _open(path: Path) -> IO[str]:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Lock files are never replaced or truncated. The kernel drops a lease
    # even after a crash. Never follow a symlink out of the staging root.
    return os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+")


def try_lease(name: str, *, shared: bool = False) -> IO[str] | None:
    handle = _open(_lock_path().with_name(f".printstash-{name}.lock"))
    try:
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(handle, mode | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


@contextmanager
def serialized_startup() -> Iterator[None]:
    """Only startup and migrations wait here. No HTTP process owns the vault."""
    if not shared_runtime():
        yield
        return
    with _open(_lock_path().with_name(".printstash-startup.lock")) as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def acquire_process_lock() -> IO[str]:
    """Keep incompatible local deployments out of a shared vault."""
    handle = try_lease("api", shared=shared_runtime())
    if handle is None:
        raise RuntimeError(
            "PrintStash supports a single API process; vault lock is already held"
        )
    return handle


def release_process_lock(handle: IO[str]) -> None:
    handle.close()


def first_start(handle: IO[str]) -> bool:
    """Probe for peers under serialized_startup without keeping a leader."""
    if not shared_runtime():
        return True
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    finally:
        # A failed lock conversion can drop the original shared lock.
        fcntl.flock(handle, fcntl.LOCK_SH)
    return True
