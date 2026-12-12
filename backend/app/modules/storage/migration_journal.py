"""External fsynced activation evidence, readable before database migrations."""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from threading import RLock

from app.core.config import settings

_lock = RLock()


def journal_path() -> Path:
    return Path(settings.staging_dir) / "vault-migration" / "activation.jsonl"


def append(event: dict[str, object]) -> None:
    with _lock:
        _append(event)


def _append(event: dict[str, object]) -> None:
    path = journal_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = (json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n").encode()
    fd = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        offset = 0
        while offset < len(payload):
            offset += os.write(fd, payload[offset:])
        os.fsync(fd)
    finally:
        os.close(fd)
    parent = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(parent)
    finally:
        os.close(parent)


def events() -> list[dict[str, object]]:
    try:
        lines = journal_path().read_text().splitlines()
    except FileNotFoundError:
        return []
    result = []
    for line in lines:
        value = json.loads(line)
        if (
            not isinstance(value, dict)
            or not isinstance(value.get("phase"), str)
            or not isinstance(value.get("run_id"), str)
            or not isinstance(value.get("nonce"), str)
        ):
            raise ValueError("migration_journal_invalid")
        result.append(value)
    return result


def retains_source() -> bool:
    """The fsynced baseline protects the source until a terminal receipt.

    Use the same evidence across processes and restarts. Completed journals
    can be large, so only parse them again after the file changes.
    """
    path = journal_path()
    try:
        info = path.stat()
        return _unresolved(path, info.st_ino, info.st_size, info.st_mtime_ns)
    except FileNotFoundError:
        return False
    except OSError, ValueError, UnicodeError:
        return True


@lru_cache(maxsize=1)
def _unresolved(path: Path, inode: int, size: int, modified: int) -> bool:
    latest = {}
    for event in events():
        if event["phase"] != "first_write":
            latest[event["run_id"]] = event["phase"]
    return any(
        phase not in {"complete", "discarded", "aborted"} for phase in latest.values()
    )
