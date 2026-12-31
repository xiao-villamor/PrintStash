"""Staged files whose filesystem came back under another device number.

ZFS, Btrfs, overlay and network mounts receive their device number when they are
mounted, so a reboot can change it while every file stays the same. Receipts keep
the number they saw, and every custody check compares it. The first startup proves
each file by the rest of its receipt and records the new number, before anything
is imported or cleaned up. A file that cannot be proven keeps its old receipt and
is refused as before.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from sqlalchemy import update
from sqlmodel import col, select

from app.db.affected import affected
from app.db.models import StagingLease
from app.db.models.ingestion_scratch import IngestionScratchWindow
from app.db.session import SessionFactory
from app.db.transactions import begin_write
from app.modules.work.staging_receipts import quarantine_entry_path

from .moved_bytes import identity_of_received
from .scratch_windows import retired_name
from .staging_leases import carries_capture_marker


def rebind_remounted_staging(session_factory: SessionFactory) -> int:
    """Record the current device of every staged file proven unchanged."""
    with session_factory.scoped_session() as session:
        leases = session.exec(
            select(StagingLease).where(col(StagingLease.inode).is_not(None))
        ).all()
        windows = session.exec(select(IngestionScratchWindow)).all()
    moved_leases = [
        (lease, device)
        for lease in leases
        if (device := _lease_device(lease)) is not None
    ]
    moved_windows = [
        (window, device)
        for window in windows
        if (device := _window_device(window)) is not None
    ]
    if not moved_leases and not moved_windows:
        return 0
    rebound = 0
    with session_factory.scoped_session() as session:
        begin_write(session, immediate=True)
        for lease, device in moved_leases:
            rebound += affected(
                session,
                update(StagingLease)
                .where(
                    col(StagingLease.id) == lease.id,
                    col(StagingLease.device) == lease.device,
                    col(StagingLease.inode) == lease.inode,
                )
                .values(device=device),
            )
        for window, device in moved_windows:
            recorded = {
                name: device
                for name in ("lock_device", "device", "output_device")
                if getattr(window, name) is not None
            }
            rebound += affected(
                session,
                update(IngestionScratchWindow)
                .where(
                    col(IngestionScratchWindow.id) == window.id,
                    col(IngestionScratchWindow.parent_device) == window.parent_device,
                )
                .values(parent_device=device, **recorded),
            )
        session.commit()
    return rebound


def _entry(path: Path | None) -> os.stat_result | None:
    if path is None:
        return None
    try:
        return path.lstat()
    except OSError:
        return None


def _lease_device(lease: StagingLease) -> int | None:
    """The device now holding the leased file, when only that number changed."""
    path = Path(lease.path)
    for candidate in (path, quarantine_entry_path(path, lease.id)):
        found = _entry(candidate)
        if (
            candidate is not None
            and found is not None
            and stat.S_ISREG(found.st_mode)
            and found.st_ino == lease.inode
            and found.st_dev != lease.device
            and _is_leased_file(lease, candidate, found, quarantined=candidate != path)
        ):
            return found.st_dev
    return None


def _is_leased_file(
    lease: StagingLease, candidate: Path, found: os.stat_result, *, quarantined: bool
) -> bool:
    slot_id = lease.capture_upload_slot_id or lease.capture_upload_slot_origin_id
    if slot_id is not None:
        return carries_capture_marker(candidate, slot_id)
    if not quarantined and found.st_ctime_ns != lease.ctime_ns:
        return False
    try:
        received = identity_of_received(
            candidate, digest=lease.sha256, size_bytes=lease.size_bytes
        )
    except OSError:
        return False
    return received is not None and os.path.samestat(received, found)


def _window_device(window: IngestionScratchWindow) -> int | None:
    """The device now holding a whole workspace, when only that number changed.

    Its cleanup still checks the ownership token inside the workspace.
    """
    directory = Path(window.path)
    parent = _entry(directory.parent)
    if (
        parent is None
        or not stat.S_ISDIR(parent.st_mode)
        or parent.st_ino != window.parent_inode
        or parent.st_dev == window.parent_device
    ):
        return None
    recorded = [(Path(window.lock_path), window.lock_device, window.lock_inode)]
    for location in (directory, directory.with_name(retired_name(window.id))):
        recorded.append((location, window.device, window.inode))
        if window.output_name is not None:
            recorded.append(
                (
                    location / window.output_name,
                    window.output_device,
                    window.output_inode,
                )
            )
    for path, device, inode in recorded:
        found = _entry(path)
        if device not in (None, window.parent_device) or (
            found is not None and (found.st_dev, found.st_ino) != (parent.st_dev, inode)
        ):
            return None
    return parent.st_dev
