"""Staged files survive a reboot that renumbers their filesystem.

ZFS, Btrfs, overlay and network mounts get their device number when they are
mounted. If this goes red, a reboot strands Pending Imports whose files never
changed: they can be neither imported nor dismissed, and their space stays charged.
Going red the other way is worse: a file that replaced ours would be taken for it,
imported in its place or deleted.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from pathlib import Path

import pytest
from sqlmodel import Session

from app.core.config import settings
from app.db.models import CapacityReservation, StagingLease
from app.db.models.ingestion_scratch import IngestionScratchWindow
from app.db.session import get_session_factory
from app.modules.ingestion import scratch_windows, staging_leases
from app.modules.ingestion.staging_remount import rebind_remounted_staging
from app.modules.work.staging_receipts import quarantine_entry_path

BYTES = b"solid staged\nendsolid staged\n"

type StageReview = Callable[..., tuple[StagingLease, Path]]


def _rebind(session: Session) -> int:
    session.commit()
    rebound = rebind_remounted_staging(get_session_factory())
    session.expire_all()
    return rebound


def _remount(session: Session, *rows: StagingLease | IngestionScratchWindow) -> None:
    """Leave the device numbers recorded before the filesystem was mounted again."""
    for row in rows:
        for name in ("device", "parent_device", "lock_device", "output_device"):
            if getattr(row, name, None) is not None:
                setattr(row, name, getattr(row, name) + 1)
        session.add(row)
    session.commit()


def _mark(path: Path, slot_id: str) -> None:
    os.setxattr(path, staging_leases._CAPTURE_MARKER, slot_id.encode())


@pytest.fixture
def staged_review(
    db_session: Session, local_storage: Path, make_user, make_inbox_item, tmp_path: Path
) -> StageReview:
    """A Pending Import waiting for review, with the file it was given."""

    def make(name: str = "part") -> tuple[StagingLease, Path]:
        owner = make_user()
        item = make_inbox_item(owner)
        path = tmp_path / f"{name}.stl"
        path.write_bytes(BYTES)
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=item.id,
            owner_user_id=owner.id,
            path=path,
            size_bytes=len(BYTES),
            sha256=hashlib.sha256(BYTES).hexdigest(),
        )
        db_session.commit()
        return lease, path

    return make


@pytest.fixture
def spool(
    db_session: Session,
    local_storage: Path,
    make_user,
    make_inbox_item,
    make_capture_slot,
) -> tuple[StagingLease, Path, str]:
    """An upload from the browser extension that stopped before its last byte."""
    owner = make_user()
    slot = make_capture_slot(make_inbox_item(owner), size_bytes=64)
    lease = staging_leases.create_capture_slot_lease(
        db_session,
        slot_id=slot.id,
        owner_user_id=owner.id,
        destination_key="capture/key",
        size_bytes=64,
        sha256=slot.sha256,
    )
    path = staging_leases.prepare_capture_slot_staging(db_session, slot_id=slot.id)
    path.write_bytes(b"first part")
    return lease, path, slot.id


@pytest.fixture
def abandoned_window(local_storage: Path) -> scratch_windows.ScratchWindow:
    """A workspace whose process died with an output in it."""
    window = scratch_windows.create_window(
        kind=scratch_windows.WindowKind.LOCAL_COPY, max_bytes=16
    )
    output = window.directory / "part.gcode"
    output.write_bytes(b"owned")
    window.seal(output)
    window.detach()
    return window


class TestRebindReviewLeases:
    def test_a_remounted_file_can_be_dismissed(
        self, db_session: Session, staged_review: StageReview
    ) -> None:
        lease, path = staged_review()
        _remount(db_session, lease)

        assert _rebind(db_session) == 1

        assert staging_leases.dismiss_review_lease(
            db_session, inbox_item_id=lease.inbox_item_id
        )
        assert not path.exists()

    def test_a_file_interrupted_during_removal_can_still_be_removed(
        self, db_session: Session, staged_review: StageReview
    ) -> None:
        lease, path = staged_review()
        quarantine = quarantine_entry_path(path, lease.id)
        assert quarantine is not None
        quarantine.parent.mkdir(mode=0o700)
        path.rename(quarantine)
        _remount(db_session, lease)

        assert _rebind(db_session) == 1

        assert staging_leases.dismiss_review_lease(
            db_session, inbox_item_id=lease.inbox_item_id
        )
        assert not quarantine.exists()

    def test_changes_nothing_while_the_device_is_the_recorded_one(
        self, db_session: Session, staged_review: StageReview
    ) -> None:
        lease, path = staged_review()

        assert _rebind(db_session) == 0

        assert lease.device == path.stat().st_dev

    def test_each_file_is_proven_on_its_own(
        self, db_session: Session, staged_review: StageReview
    ) -> None:
        kept, kept_path = staged_review("kept")
        lost, lost_path = staged_review("lost")
        lost_path.unlink()
        _remount(db_session, kept, lost)

        assert _rebind(db_session) == 1

        assert staging_leases.still_received(kept)
        assert not staging_leases.still_received(lost)

    @pytest.mark.parametrize(
        "change", ["replaced", "rewritten", "digest", "symlink", "unreadable"]
    )
    def test_refuses_a_file_it_cannot_prove(
        self,
        db_session: Session,
        staged_review: StageReview,
        monkeypatch: pytest.MonkeyPatch,
        change: str,
    ) -> None:
        lease, path = staged_review()
        if change == "replaced":
            other = path.with_suffix(".other")
            other.write_bytes(BYTES)
            lease.ctime_ns = other.stat().st_ctime_ns
            other.replace(path)
        elif change == "rewritten":
            path.write_bytes(BYTES.swapcase())
        elif change == "digest":
            lease.sha256 = "0" * 64
        elif change == "symlink":
            target = path.rename(path.with_suffix(".elsewhere"))
            path.symlink_to(target)
        else:
            real_open = os.open

            def refuse(name, *args, **kwargs):
                if name == path:
                    raise PermissionError("staged file cannot be read")
                return real_open(name, *args, **kwargs)

            monkeypatch.setattr(os, "open", refuse)
        _remount(db_session, lease)
        recorded = lease.device

        assert _rebind(db_session) == 0

        assert lease.device == recorded
        assert not staging_leases.dismiss_review_lease(
            db_session, inbox_item_id=lease.inbox_item_id
        )
        assert path.exists()


class TestRebindCaptureSpools:
    def test_a_marked_partial_upload_can_be_removed(
        self, db_session: Session, spool: tuple[StagingLease, Path, str]
    ) -> None:
        lease, path, slot_id = spool
        _mark(path, slot_id)
        _remount(db_session, lease)

        assert _rebind(db_session) == 1

        assert staging_leases.remove_capture_slot_staging(db_session, lease=lease)
        assert not path.exists()

    @pytest.mark.parametrize("marker", [None, "another-slot"])
    def test_keeps_a_partial_upload_without_its_own_mark(
        self,
        db_session: Session,
        spool: tuple[StagingLease, Path, str],
        marker: str | None,
    ) -> None:
        lease, path, slot_id = spool
        _mark(path, slot_id)
        if marker is None:
            os.removexattr(path, staging_leases._CAPTURE_MARKER)
        else:
            _mark(path, marker)
        _remount(db_session, lease)

        assert _rebind(db_session) == 0

        assert path.read_bytes() == b"first part"


class TestRebindScratchWindows:
    def test_an_abandoned_workspace_returns_its_space(
        self, db_session: Session, abandoned_window: scratch_windows.ScratchWindow
    ) -> None:
        window = abandoned_window
        row = db_session.get(IngestionScratchWindow, window.id)
        assert row is not None
        _remount(db_session, row)
        assert not scratch_windows.cleanup_window(window.id)

        assert _rebind(db_session) == 1

        assert scratch_windows.cleanup_window(window.id)
        assert not window.directory.exists()
        db_session.expire_all()
        assert db_session.get(CapacityReservation, window.operation_id) is None

    @pytest.mark.parametrize("entry", ["lock", "directory", "output"])
    def test_keeps_a_workspace_with_a_replaced_entry(
        self,
        db_session: Session,
        abandoned_window: scratch_windows.ScratchWindow,
        entry: str,
    ) -> None:
        window = abandoned_window
        row = db_session.get(IngestionScratchWindow, window.id)
        assert row is not None
        path = {
            "lock": Path(row.lock_path),
            "directory": window.directory,
            "output": window.directory / "part.gcode",
        }[entry]
        path.rename(settings.incoming_dir / "displaced")
        path.mkdir() if entry == "directory" else path.write_bytes(b"foreign")
        _remount(db_session, row)

        assert _rebind(db_session) == 0

        assert not scratch_windows.cleanup_window(window.id)
        assert path.exists()
