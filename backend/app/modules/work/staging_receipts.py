from __future__ import annotations

import os
import stat
from pathlib import Path

from app.db.models import StagingLease


def quarantine_entry_path(path: Path, receipt_id: str) -> Path | None:
    """Return the deterministic private receipt path, if its id is safe."""
    if not receipt_id or any(
        character
        not in "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-_"
        for character in receipt_id
    ):
        return None
    return path.parent / ".printstash-staging-quarantine" / f"{receipt_id}.entry"


def entry_present(path: Path | None) -> bool:
    """Return whether a directory entry exists, including a symlink or error."""
    if path is None:
        return False
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def matching_path(lease: StagingLease) -> Path | None:
    """Return the recorded path only when it is still the received file."""
    if None in (lease.device, lease.inode, lease.ctime_ns):
        return None
    path = Path(lease.path)
    try:
        current = path.lstat()
    except OSError:
        return None
    return path if matches(lease, current) else None


def matches(lease: StagingLease, current: os.stat_result) -> bool:
    return stat.S_ISREG(current.st_mode) and (
        current.st_dev,
        current.st_ino,
        current.st_ctime_ns,
        current.st_size,
    ) == (lease.device, lease.inode, lease.ctime_ns, lease.size_bytes)


def releasable(lease: StagingLease) -> bool:
    if lease.capture_upload_slot_origin_id is not None:
        return False
    return matching_path(lease) is not None or (
        not entry_present(Path(lease.path))
        and not entry_present(quarantine_entry_path(Path(lease.path), lease.id))
    )
