"""The receipt that proves PrintStash owns a file in the staging directory.

Staging holds bytes that are not yet library artifacts, and the lease is the only
thing that says which of them are ours. Every operation here is therefore about
*exactly one owner*: a transfer between owners is atomic and leaves precisely one,
because zero means bytes nothing will clean up and two means two callers each
believe they may delete the same file.

The prune rows are the dangerous side. Expiry unlinks the **exact** recorded file,
proven by device and inode — and refuses to unlink a path that has been replaced
since the lease was written, without deleting it. A replaced path is somebody
else's file at a predictable location.

The cascade row exists because a lease outliving its Inbox item is a leak, and the
migration row because lease data has to survive an upgrade in both directions:
losing it turns staged uploads into unownable bytes.

The matcher rows at the bottom are where that proof is actually enforced, and they
are the reason the rest is safe. The recorded path is a string; by the time a lease
expires, the file at that path may have been replaced, may be a symlink into
somebody's library, or may be a directory. So every lease carries the device, inode
and ctime of the file it was taken on, and the matcher hands back a path **only**
when all of them still agree. Everything else returns `None`, and `None` means
"leave it alone", never "delete it anyway".

Capture spools are the one exception, and a deliberate one: their bytes are written
into the recorded inode while the request is in flight, so size and ctime
legitimately change. Device and inode still hold, and on a filesystem that supports
it an extended attribute carries the slot id — so a *replacement* at the same
deterministic path, even one that reuses the inode number, is refused. On a
filesystem without xattrs the device/inode proof is the fallback, and the path is
still never recursively scanned.

A browser upload writes into a deterministic path in the staging directory, so a
process killed mid-upload leaves a partial file exactly where the next attempt
wants to write. Recovery has to remove that partial — otherwise the slot is stuck
forever — and it must do so on the evidence of the *lease*, not the path. It removes
a partial it can prove it owns by device and inode, and **preserves** a file at the
same path that it cannot: either a foreign file, or a replacement written after the
lease was recorded. Deleting on path alone would make a predictable staging path a
way to delete arbitrary files.
"""

from __future__ import annotations

import errno
import hashlib
import os
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, delete, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

import app.modules.ingestion.staging_cleanup as staging_cleanup
from alembic import command
from app.core.config import _overlay, settings
from app.core.time import utcnow
from app.db.models import InboxItem, JobKind, JobState, StagingLease, User
from app.modules.ingestion import staging_leases
from app.modules.ingestion.inbox import capture_sessions
from app.modules.work import staging_receipts
from tests.factories import build_job, build_user
from tests.integration.api.v1.inbox.conftest import slot_payload
from tests.paths import ALEMBIC_DIR, ALEMBIC_INI


def _inbox(session: Session, user: User) -> InboxItem:
    row = InboxItem(owner_user_id=user.id)
    session.add(row)
    session.flush()
    return row


class TestEntryHelpers:
    def test_cleans_owned_file_without_hardlinks(self, tmp_path, monkeypatch):
        path = tmp_path / "owned"
        path.write_bytes(b"owned staging bytes")
        info = path.stat()

        def unsupported(*args, **kwargs):
            raise OSError(errno.EPERM, "no hard links")

        monkeypatch.setattr(os, "link", unsupported)
        assert staging_leases.quarantine_owned_file(
            path,
            receipt_id="receipt-1",
            device=info.st_dev,
            inode=info.st_ino,
            ctime_ns=info.st_ctime_ns,
            size_bytes=info.st_size,
        )
        assert not path.exists()
        assert not (tmp_path / ".printstash-staging-quarantine").exists()

    @pytest.mark.parametrize("origin", ["created-now", "left-by-earlier-run"])
    def test_cleans_when_inherited_acl_grants_group_access(
        self, tmp_path: Path, inherited_group_access: None, origin: str
    ) -> None:
        # TrueNAS NFSv4 datasets create the quarantine as 0770 (#836). Cleanup
        # makes it private instead of refusing every dismissal.
        path = tmp_path / "capture-slot.upload"
        path.write_bytes(b"owned partial")
        info = path.stat()
        if origin == "left-by-earlier-run":
            (tmp_path / ".printstash-staging-quarantine").mkdir()
        real_rmdir = os.rmdir
        modes: list[int] = []

        def observe(name, *args, **kwargs):
            modes.append(os.stat(name, **kwargs).st_mode & 0o7777)
            return real_rmdir(name, *args, **kwargs)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(os, "rmdir", observe)
            assert staging_leases.quarantine_owned_file(
                path,
                receipt_id="slot-1",
                device=info.st_dev,
                inode=info.st_ino,
                ctime_ns=info.st_ctime_ns,
                size_bytes=info.st_size,
            )
        assert modes == [0o700]
        assert not path.exists()
        assert not (tmp_path / ".printstash-staging-quarantine").exists()

    def test_keeps_the_file_when_the_quarantine_cannot_be_made_private(
        self,
        tmp_path: Path,
        inherited_group_access: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # With aclmode=restricted the dataset refuses chmod; group members
        # could reach the quarantine, so the bytes are not moved into it.
        path = tmp_path / "capture-slot.upload"
        path.write_bytes(b"owned partial")
        info = path.stat()

        def refuse(fd: int, mode: int) -> None:
            raise PermissionError(errno.EPERM, "chmod refused by the ACL mode")

        monkeypatch.setattr(os, "fchmod", refuse)

        assert not staging_leases.quarantine_owned_file(
            path,
            receipt_id="slot-1",
            device=info.st_dev,
            inode=info.st_ino,
            ctime_ns=info.st_ctime_ns,
            size_bytes=info.st_size,
        )
        assert path.read_bytes() == b"owned partial"
        assert list((tmp_path / ".printstash-staging-quarantine").iterdir()) == []

    @pytest.mark.parametrize("receipt_id", ["", "unsafe/receipt"])
    def test_unsafe_receipt_id_has_no_quarantine_destination(
        self, tmp_path: Path, receipt_id: str
    ) -> None:
        assert (
            staging_receipts.quarantine_entry_path(tmp_path / "upload", receipt_id)
            is None
        )

    def test_absent_quarantine_destination_is_not_present(self) -> None:
        assert staging_receipts.entry_present(None) is False

    def test_quarantines_owned_file_without_xattrs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "capture-slot"
        path.write_bytes(b"owned partial")
        info = path.lstat()

        def unsupported(_path: object, _name: object) -> bytes:
            raise OSError(getattr(errno, "ENOTSUP", 95), "not supported")

        monkeypatch.setattr(staging_leases.os, "getxattr", unsupported, raising=False)

        assert staging_leases.quarantine_owned_file(
            path,
            receipt_id="slot-1",
            device=info.st_dev,
            inode=info.st_ino,
            marker=b"slot-1",
        )
        assert not path.exists()
        assert not (tmp_path / ".printstash-staging-quarantine").exists()


class TestTransfer:
    def test_a_transfer_leaves_exactly_one_owner(
        self, db_session: Session, tmp_path: Path
    ) -> None:
        user = build_user(db_session, "lease-user")
        inbox = _inbox(db_session, user)
        staged = tmp_path / "capture.stl"
        staged.write_bytes(b"staged")
        staging_leases.create_review_lease(
            db_session,
            inbox_item_id=inbox.id,
            owner_user_id=user.id,
            path=staged,
            size_bytes=6,
            sha256="c" * 64,
        )
        with pytest.raises(staging_leases.StagingLeaseError):
            staging_leases.transfer_inbox_to_job(
                db_session, inbox_item_id=inbox.id, job_id="missing"
            )
        lease = db_session.exec(
            select(StagingLease).where(StagingLease.inbox_item_id == inbox.id)
        ).one()
        assert lease.job_id is None
        job = build_job(db_session, kind=JobKind.INGESTION_INBOX_IMPORT, owner=user)
        transferred = staging_leases.transfer_inbox_to_job(
            db_session, inbox_item_id=inbox.id, job_id=job.id
        )
        assert transferred.inbox_item_id is None
        assert transferred.job_id == job.id
        db_session.commit()
        with pytest.raises(IntegrityError):
            db_session.add(
                StagingLease(
                    id="invalid-owner",
                    path="/tmp/invalid",
                    size_bytes=1,
                    sha256="d" * 64,
                    expires_at=utcnow(),
                )
            )
            db_session.commit()
        db_session.rollback()


def _job_lease(
    session: Session, user: User, tmp_path: Path, name: str, state: JobState
) -> StagingLease:
    staged = tmp_path / name
    staged.write_bytes(b"staged")
    job = build_job(session, kind=JobKind.INGESTION_UPLOAD, owner=user, state=state)
    return staging_leases.create_job_lease(
        session,
        job_id=job.id,
        owner_user_id=user.id,
        path=staged,
        size_bytes=6,
        sha256="a" * 64,
    )


class TestSlotLimits:
    """Which staged inputs count toward the per-user and instance slot limits.

    The slot limits bound work in flight. Failed imports keep their input for a
    retry, and Pending Imports wait for review, so neither is work in flight:
    counting them let four ordinary failures block every upload by that user for
    a day (benchmark A). The byte cap still counts every staged byte.
    """

    @pytest.fixture(autouse=True)
    def _two_slots(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(_overlay, "staging_max_active_per_user", 2)
        monkeypatch.setitem(_overlay, "staging_max_pending", 2)
        # The test directory may sit on a small tmpfs; only the slots are tested.
        monkeypatch.setitem(_overlay, "staging_min_free_gb", 0)

    @pytest.mark.parametrize(
        "state", [JobState.FAILED, JobState.COMPLETED, JobState.CANCELLED]
    )
    def test_a_settled_import_frees_its_slot(
        self, db_session: Session, tmp_path: Path, state: JobState
    ) -> None:
        user = build_user(db_session, "slot-user")
        _job_lease(db_session, user, tmp_path, "one.stl", state)
        _job_lease(db_session, user, tmp_path, "two.stl", state)

        lease = _job_lease(db_session, user, tmp_path, "three.stl", JobState.QUEUED)

        assert lease.job_id is not None

    def test_a_pending_import_awaiting_review_frees_its_slot(
        self, db_session: Session, tmp_path: Path
    ) -> None:
        user = build_user(db_session, "slot-user")
        for name in ("one.stl", "two.stl"):
            staged = tmp_path / name
            staged.write_bytes(b"staged")
            staging_leases.create_review_lease(
                db_session,
                inbox_item_id=_inbox(db_session, user).id,
                owner_user_id=user.id,
                path=staged,
                size_bytes=6,
                sha256="b" * 64,
            )

        lease = _job_lease(db_session, user, tmp_path, "three.stl", JobState.QUEUED)

        assert lease.job_id is not None

    @pytest.mark.parametrize(
        "state", [JobState.QUEUED, JobState.RUNNING, JobState.INTERRUPTED]
    )
    def test_an_import_in_flight_holds_its_slot(
        self, db_session: Session, tmp_path: Path, state: JobState
    ) -> None:
        user = build_user(db_session, "slot-user")
        _job_lease(db_session, user, tmp_path, "one.stl", state)
        _job_lease(db_session, user, tmp_path, "two.stl", state)

        with pytest.raises(staging_leases.StagingCapacityExceeded):
            _job_lease(db_session, user, tmp_path, "three.stl", JobState.QUEUED)

    def test_a_failed_import_still_counts_toward_the_byte_cap(
        self, db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        user = build_user(db_session, "slot-user")
        failed = _job_lease(db_session, user, tmp_path, "one.stl", JobState.FAILED)
        db_session.exec(
            text("UPDATE staging_leases SET size_bytes = :size WHERE id = :id"),
            params={"size": 1024**3, "id": failed.id},
        )
        monkeypatch.setitem(_overlay, "staging_max_gb", 1)

        with pytest.raises(staging_leases.StagingCapacityExceeded):
            _job_lease(db_session, user, tmp_path, "two.stl", JobState.QUEUED)


class TestCascade:
    def test_inbox_delete_cascades_review_lease(
        self, db_session: Session, tmp_path: Path
    ) -> None:
        user = build_user(db_session, "lease-user")
        inbox = _inbox(db_session, user)
        staged = tmp_path / "capture.obj"
        staged.write_bytes(b"staged")
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=inbox.id,
            owner_user_id=user.id,
            path=staged,
            size_bytes=6,
            sha256="e" * 64,
        )
        lease_id = lease.id
        db_session.commit()
        db_session.exec(delete(InboxItem).where(InboxItem.id == inbox.id))
        db_session.commit()
        assert db_session.get(StagingLease, lease_id) is None


class TestPruneExpired:
    @pytest.mark.parametrize("path_state", ["present", "missing", "unreadable"])
    def test_legacy_lease_without_identity_never_authorizes_unlink(
        self, db_session, tmp_path, monkeypatch, make_inbox_item, make_user, path_state
    ):
        user = make_user("legacy-staging-owner")
        inbox = make_inbox_item(user)
        path = tmp_path / "legacy-stage.gcode"
        path.write_bytes(b"retained")
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=inbox.id,
            owner_user_id=user.id,
            path=path,
            size_bytes=8,
            sha256="a" * 64,
        )
        lease.device = None
        lease.inode = None
        lease.expires_at = utcnow() - timedelta(seconds=1)
        db_session.commit()
        lease_id = lease.id
        if path_state == "missing":
            path.unlink()
        elif path_state == "unreadable":
            real_lstat = Path.lstat

            def inaccessible(candidate, *args, **kwargs):
                if candidate == path:
                    raise PermissionError("denied")
                return real_lstat(candidate, *args, **kwargs)

            monkeypatch.setattr(Path, "lstat", inaccessible)
        assert staging_cleanup.prune_expired(db_session) == (
            (1, 0) if path_state == "missing" else (0, 0)
        )
        assert (db_session.get(StagingLease, lease_id) is None) is (
            path_state == "missing"
        )
        if path_state != "missing":
            assert path.read_bytes() == b"retained"

    def test_prune_expired_unlinks_exact_file(
        self, db_session: Session, tmp_path: Path
    ) -> None:
        user = build_user(db_session, "lease-user")
        inbox = _inbox(db_session, user)
        staged = tmp_path / "capture.gcode"
        staged.write_bytes(b"staged")
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=inbox.id,
            owner_user_id=user.id,
            path=staged,
            size_bytes=6,
            sha256="b" * 64,
        )
        lease.expires_at = utcnow() - timedelta(seconds=1)
        db_session.commit()
        assert staging_cleanup.prune_expired(db_session) == (1, 1)
        db_session.commit()
        assert not staged.exists()
        assert db_session.get(StagingLease, lease.id) is None

    def test_prune_preserves_replacement_with_expired_lease(
        self,
        db_session: Session,
        tmp_path: Path,
    ) -> None:
        user = build_user(db_session, "lease-prune-replacement")
        inbox = _inbox(db_session, user)
        staged = tmp_path / "replacement.gcode"
        staged.write_bytes(b"original")
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=inbox.id,
            owner_user_id=user.id,
            path=staged,
            size_bytes=8,
            sha256="b" * 64,
        )
        lease.expires_at = utcnow() - timedelta(seconds=1)
        db_session.commit()
        staged.unlink()
        staged.write_bytes(b"replacement")

        assert staging_cleanup.prune_expired(db_session) == (0, 0)
        assert staged.read_bytes() == b"replacement"
        assert db_session.get(StagingLease, lease.id) is not None

    def test_prune_preserves_both_objects_when_path_changes_during_quarantine(
        self,
        db_session: Session,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user = build_user(db_session, "lease-prune-quarantine-race")
        inbox = _inbox(db_session, user)
        staged = tmp_path / "race.gcode"
        staged.write_bytes(b"original")
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=inbox.id,
            owner_user_id=user.id,
            path=staged,
            size_bytes=8,
            sha256="b" * 64,
        )
        lease.expires_at = utcnow() - timedelta(seconds=1)
        db_session.commit()
        moved_elsewhere = tmp_path / "prune-moved.gcode"
        real_rename = staging_leases.os.rename

        def race_rename(source, destination, *, src_dir_fd=None, dst_dir_fd=None):
            real_rename(staged, moved_elsewhere)
            staged.write_bytes(b"replacement")
            return real_rename(
                source,
                destination,
                src_dir_fd=src_dir_fd,
                dst_dir_fd=dst_dir_fd,
            )

        monkeypatch.setattr(staging_leases.os, "rename", race_rename)

        assert staging_cleanup.prune_expired(db_session) == (0, 0)
        assert staged.read_bytes() == b"replacement"
        assert moved_elsewhere.read_bytes() == b"original"
        assert db_session.get(StagingLease, lease.id) is not None

    def test_prune_retries_a_retained_quarantine_after_unlink_failure(
        self,
        db_session: Session,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user = build_user(db_session, "lease-prune-retry")
        inbox = _inbox(db_session, user)
        staged = tmp_path / "retry.gcode"
        staged.write_bytes(b"original")
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=inbox.id,
            owner_user_id=user.id,
            path=staged,
            size_bytes=8,
            sha256="b" * 64,
        )
        lease.expires_at = utcnow() - timedelta(seconds=1)
        db_session.commit()
        real_unlink = staging_leases.os.unlink
        failures = 0

        def fail_once(path, *args, **kwargs):
            nonlocal failures
            if str(path).endswith(".entry") and failures == 0:
                failures += 1
                raise OSError("quarantine unlink failure")
            return real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(staging_leases.os, "unlink", fail_once)
        assert staging_cleanup.prune_expired(db_session) == (0, 0)
        assert db_session.get(StagingLease, lease.id) is not None
        assert list(tmp_path.rglob("*.entry"))

        monkeypatch.setattr(staging_leases.os, "unlink", real_unlink)
        assert staging_cleanup.prune_expired(db_session) == (1, 1)
        assert db_session.get(StagingLease, lease.id) is None
        assert not list(tmp_path.rglob("*.entry"))


class TestUnlink:
    def test_review_lease_rejects_replaced_path_without_unlink(
        self, db_session: Session, tmp_path: Path
    ) -> None:
        user = build_user(db_session, "lease-user")
        inbox = _inbox(db_session, user)
        staged = tmp_path / "capture.3mf"
        staged.write_bytes(b"original")
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=inbox.id,
            owner_user_id=user.id,
            path=staged,
            size_bytes=8,
            sha256="a" * 64,
        )
        db_session.commit()
        staged.unlink()
        staged.write_bytes(b"replacement")
        assert (
            staging_leases.dismiss_review_lease(db_session, inbox_item_id=inbox.id)
            is False
        )
        assert staged.read_bytes() == b"replacement"
        # The receipt is stale, so it no longer owns the replacement. Keep the
        # lease charged until an operator/retry can prove the original is gone.
        assert db_session.get(StagingLease, lease.id) is not None

    @pytest.mark.parametrize("hardlinks", [True, False], ids=["hardlinks", "unraid"])
    def test_dismiss_preserves_both_objects_when_path_changes_during_quarantine(
        self,
        db_session: Session,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        hardlinks: bool,
    ) -> None:
        if not hardlinks:

            def unsupported(*args, **kwargs):
                raise OSError(errno.EPERM, "no hard links")

            monkeypatch.setattr(os, "link", unsupported)
        user = build_user(db_session, "lease-quarantine-race")
        inbox = _inbox(db_session, user)
        staged = tmp_path / "race.3mf"
        staged.write_bytes(b"original")
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=inbox.id,
            owner_user_id=user.id,
            path=staged,
            size_bytes=8,
            sha256="a" * 64,
        )
        db_session.commit()
        moved_elsewhere = tmp_path / "moved-by-writer.3mf"
        real_rename = staging_leases.os.rename

        def race_rename(source, destination, *, src_dir_fd=None, dst_dir_fd=None):
            real_rename(staged, moved_elsewhere)
            staged.write_bytes(b"replacement")
            return real_rename(
                source,
                destination,
                src_dir_fd=src_dir_fd,
                dst_dir_fd=dst_dir_fd,
            )

        monkeypatch.setattr(staging_leases.os, "rename", race_rename)

        assert (
            staging_leases.dismiss_review_lease(db_session, inbox_item_id=inbox.id)
            is False
        )
        assert staged.read_bytes() == b"replacement"
        assert moved_elsewhere.read_bytes() == b"original"
        assert db_session.get(StagingLease, lease.id) is not None

    def test_dismiss_keeps_lease_when_quarantine_removal_fails(
        self,
        db_session: Session,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user = build_user(db_session, "lease-quarantine-failure")
        inbox = _inbox(db_session, user)
        staged = tmp_path / "failure.3mf"
        staged.write_bytes(b"staged")
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=inbox.id,
            owner_user_id=user.id,
            path=staged,
            size_bytes=6,
            sha256="a" * 64,
        )
        db_session.commit()
        real_unlink = staging_leases.os.unlink

        def fail_quarantine_unlink(path, *args, **kwargs):
            if str(path).endswith(".entry"):
                raise OSError("quarantine filesystem failure")
            return real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(staging_leases.os, "unlink", fail_quarantine_unlink)

        assert (
            staging_leases.dismiss_review_lease(db_session, inbox_item_id=inbox.id)
            is False
        )
        assert db_session.get(StagingLease, lease.id) is not None
        assert not staged.exists()
        assert list(tmp_path.rglob("*.entry"))

    def test_dismiss_retries_a_retained_quarantine_after_unlink_failure(
        self,
        db_session: Session,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user = build_user(db_session, "lease-dismiss-retry")
        inbox = _inbox(db_session, user)
        staged = tmp_path / "retry.3mf"
        staged.write_bytes(b"staged")
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=inbox.id,
            owner_user_id=user.id,
            path=staged,
            size_bytes=6,
            sha256="a" * 64,
        )
        db_session.commit()
        real_unlink = staging_leases.os.unlink
        failures = 0

        def fail_once(path, *args, **kwargs):
            nonlocal failures
            if str(path).endswith(".entry") and failures == 0:
                failures += 1
                raise OSError("quarantine unlink failure")
            return real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(staging_leases.os, "unlink", fail_once)
        assert (
            staging_leases.dismiss_review_lease(db_session, inbox_item_id=inbox.id)
            is False
        )
        assert db_session.get(StagingLease, lease.id) is not None
        assert list(tmp_path.rglob("*.entry"))

        monkeypatch.setattr(staging_leases.os, "unlink", real_unlink)
        assert (
            staging_leases.dismiss_review_lease(db_session, inbox_item_id=inbox.id)
            is True
        )
        assert db_session.get(StagingLease, lease.id) is None
        assert not list(tmp_path.rglob("*.entry"))

    def test_dismiss_retries_after_quarantine_fsync_failure(
        self,
        db_session: Session,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user = build_user(db_session, "lease-dismiss-fsync-retry")
        inbox = _inbox(db_session, user)
        staged = tmp_path / "fsync-retry.3mf"
        staged.write_bytes(b"staged")
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=inbox.id,
            owner_user_id=user.id,
            path=staged,
            size_bytes=6,
            sha256="a" * 64,
        )
        db_session.commit()
        (tmp_path / ".printstash-staging-quarantine").mkdir(mode=0o700)
        real_fsync = staging_leases.os.fsync
        failures = 0

        def fail_once(fd):
            nonlocal failures
            if failures == 0:
                failures += 1
                raise OSError("quarantine fsync failure")
            return real_fsync(fd)

        monkeypatch.setattr(staging_leases.os, "fsync", fail_once)
        assert (
            staging_leases.dismiss_review_lease(db_session, inbox_item_id=inbox.id)
            is False
        )
        assert db_session.get(StagingLease, lease.id) is not None
        assert list(tmp_path.rglob("*.entry"))

        monkeypatch.setattr(staging_leases.os, "fsync", real_fsync)
        assert (
            staging_leases.dismiss_review_lease(db_session, inbox_item_id=inbox.id)
            is True
        )
        assert db_session.get(StagingLease, lease.id) is None
        assert not list(tmp_path.rglob("*.entry"))

    def test_dismiss_preserves_replacement_after_final_proof(
        self,
        db_session: Session,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user = build_user(db_session, "lease-final-proof-race")
        inbox = _inbox(db_session, user)
        staged = tmp_path / "final-proof.3mf"
        staged.write_bytes(b"staged")
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=inbox.id,
            owner_user_id=user.id,
            path=staged,
            size_bytes=6,
            sha256="a" * 64,
        )
        db_session.commit()
        real_stat = staging_leases.os.stat
        q_stats = 0

        def race_stat(path, *args, **kwargs):
            nonlocal q_stats
            info = real_stat(path, *args, **kwargs)
            if str(path).endswith(".entry") and kwargs.get("dir_fd") is not None:
                q_stats += 1
                if q_stats == 2:
                    staged.write_bytes(b"replacement")
            return info

        monkeypatch.setattr(staging_leases.os, "stat", race_stat)

        assert (
            staging_leases.dismiss_review_lease(db_session, inbox_item_id=inbox.id)
            is True
        )
        assert staged.read_bytes() == b"replacement"
        assert db_session.get(StagingLease, lease.id) is None

    def test_dismiss_preserves_a_symlink_replacement(
        self, db_session: Session, tmp_path: Path
    ) -> None:
        user = build_user(db_session, "lease-symlink-replacement")
        inbox = _inbox(db_session, user)
        staged = tmp_path / "symlink.3mf"
        staged.write_bytes(b"staged")
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=inbox.id,
            owner_user_id=user.id,
            path=staged,
            size_bytes=6,
            sha256="a" * 64,
        )
        db_session.commit()
        target = tmp_path / "outside.3mf"
        target.write_bytes(b"outside")
        staged.unlink()
        staged.symlink_to(target)

        assert (
            staging_leases.dismiss_review_lease(db_session, inbox_item_id=inbox.id)
            is False
        )
        assert staged.is_symlink()
        assert target.read_bytes() == b"outside"
        assert db_session.get(StagingLease, lease.id) is not None

    def test_review_lease_releases_accounting_when_path_is_already_gone(
        self, db_session: Session, tmp_path: Path
    ) -> None:
        """A missing exact path releases stale accounting idempotently."""
        user = build_user(db_session, "lease-user")
        inbox = _inbox(db_session, user)
        staged = tmp_path / "missing.3mf"
        staged.write_bytes(b"staged")
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=inbox.id,
            owner_user_id=user.id,
            path=staged,
            size_bytes=6,
            sha256="b" * 64,
        )
        db_session.commit()
        staged.unlink()

        released = staging_leases.dismiss_review_lease(
            db_session, inbox_item_id=inbox.id
        )

        assert released is True
        assert db_session.get(StagingLease, lease.id) is None

    def test_review_lease_survives_a_staging_directory_it_cannot_read(
        self, db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """ "Cannot tell" is not "gone", and only one of them may drop the receipt.

        An unreadable staging path — a permission change, an unmounted volume — is
        the one case where the matcher genuinely does not know whether the file is
        still ours. Releasing the lease there would abandon bytes nothing will
        ever clean up, so the receipt is kept and the dismissal reports failure.
        """
        user = build_user(db_session, "lease-user")
        inbox = _inbox(db_session, user)
        staged = tmp_path / "inaccessible.3mf"
        staged.write_bytes(b"staged")
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=inbox.id,
            owner_user_id=user.id,
            path=staged,
            size_bytes=6,
            sha256="c" * 64,
        )
        db_session.commit()

        def deny_lstat(_path: Path) -> object:
            raise PermissionError("staging unavailable")

        monkeypatch.setattr(Path, "lstat", deny_lstat)

        released = staging_leases.dismiss_review_lease(
            db_session, inbox_item_id=inbox.id
        )

        assert released is False
        assert db_session.get(StagingLease, lease.id) is not None


class TestDowngrade:
    def test_fc15_round_trips_without_losing_job_lease_data(
        self, tmp_path: Path
    ) -> None:
        config = Config(str(ALEMBIC_INI))
        config.set_main_option("script_location", str(ALEMBIC_DIR))
        url = f"sqlite:///{tmp_path / 'staging-lease.sqlite'}"
        config.set_main_option("sqlalchemy.url", url)
        command.upgrade(config, "fb14d5e8a7c3")
        engine = create_engine(url)
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO background_jobs "
                    "(id, visible, kind, state, status_json, replay_safe, attempts, created_at, updated_at) "
                    "VALUES ('old-job', 1, 'ingest', 'pending', '{}', 0, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO staging_leases "
                    "(id, path, background_job_id, size_bytes, sha256, expires_at, created_at) "
                    "VALUES ('old-lease', '/tmp/old', 'old-job', 1, :sha, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"sha": "f" * 64},
            )
        command.upgrade(config, "fc15a6e9b8d4")
        inspector = inspect(engine)
        columns = {
            column["name"]: column for column in inspector.get_columns("staging_leases")
        }
        assert columns["background_job_id"]["nullable"] is True
        assert "inbox_item_id" in columns
        assert "ix_staging_leases_inbox_item_id" in {
            index["name"] for index in inspector.get_indexes("staging_leases")
        }
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT background_job_id FROM staging_leases WHERE id = 'old-lease'"
                    )
                ).scalar_one()
                == "old-job"
            )
        command.downgrade(config, "fb14d5e8a7c3")
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT background_job_id FROM staging_leases WHERE id = 'old-lease'"
                    )
                ).scalar_one()
                == "old-job"
            )
        assert "inbox_item_id" not in {
            column["name"] for column in inspect(engine).get_columns("staging_leases")
        }
        engine.dispose()


def _mark_capture_slot(path: Path, slot_id: str) -> None:
    """Stamp the slot marker production stamps, where the platform has xattrs.

    `prepare_capture_slot_staging` sets this attribute before any request byte is
    written, so a spool that lacks it is — correctly — refused as a replacement.
    A fixture that wrote the file by hand and skipped the marker therefore built
    a state production never produces, and the test that used it passed on macOS
    (where `os.getxattr` does not exist at all, so the check is skipped) while
    failing on Linux (where a missing attribute raises `ENODATA` and the matcher
    fails closed). Stamping it here keeps the arrange step faithful on both.
    """

    setxattr = getattr(os, "setxattr", None)
    if setxattr is None:
        return
    try:
        setxattr(path, staging_leases._CAPTURE_MARKER, slot_id.encode("ascii"))
    except OSError:
        # A filesystem without xattr support; the device/inode proof is the
        # fallback there, which is its own test below.
        pass


def _lease_for(path: Path, **overrides) -> StagingLease:
    info = path.lstat()
    fields = {
        "id": "lease-1",
        "path": str(path),
        "size_bytes": info.st_size,
        "sha256": "a" * 64,
        "device": info.st_dev,
        "inode": info.st_ino,
        "ctime_ns": info.st_ctime_ns,
        "expires_at": utcnow(),
    }
    fields.update(overrides)
    return StagingLease(**fields)


class TestMatchingPath:
    def test_matches_the_file_the_lease_was_taken_on(self, tmp_path: Path) -> None:
        path = tmp_path / "staged.bin"
        path.write_bytes(b"payload")

        assert staging_receipts.matching_path(_lease_for(path)) == path

    def test_refuses_a_lease_with_no_identity_recorded(self, tmp_path: Path) -> None:
        path = tmp_path / "staged.bin"
        path.write_bytes(b"payload")

        # A lease from before identity was recorded proves nothing about the
        # file at its path, so it is never a licence to unlink.
        assert staging_receipts.matching_path(_lease_for(path, device=None)) is None

    def test_refuses_a_file_that_is_gone(self, tmp_path: Path) -> None:
        path = tmp_path / "staged.bin"
        path.write_bytes(b"payload")
        lease = _lease_for(path)
        path.unlink()

        assert staging_receipts.matching_path(lease) is None

    def test_refuses_a_path_that_is_now_a_directory(self, tmp_path: Path) -> None:
        path = tmp_path / "staged.bin"
        path.write_bytes(b"payload")
        lease = _lease_for(path)
        path.unlink()
        path.mkdir()

        assert staging_receipts.matching_path(lease) is None

    def test_refuses_a_path_that_is_now_a_symlink(self, tmp_path: Path) -> None:
        target = tmp_path / "somebodys-library.stl"
        target.write_bytes(b"not ours")
        path = tmp_path / "staged.bin"
        path.write_bytes(b"payload")
        lease = _lease_for(path)
        path.unlink()
        path.symlink_to(target)

        # This is the whole reason `lstat` is used rather than `stat`: following
        # the link would delete the user's file.
        assert staging_receipts.matching_path(lease) is None
        assert target.exists()

    def test_refuses_a_replacement_at_the_same_path(self, tmp_path: Path) -> None:
        path = tmp_path / "staged.bin"
        path.write_bytes(b"payload")
        lease = _lease_for(path)
        replacement = tmp_path / "replacement.bin"
        replacement.write_bytes(b"payload")
        replacement.replace(path)

        assert staging_receipts.matching_path(lease) is None

    def test_refuses_a_file_whose_size_changed(self, tmp_path: Path) -> None:
        path = tmp_path / "staged.bin"
        path.write_bytes(b"payload")
        lease = _lease_for(path, size_bytes=999)

        # An ordinary lease is taken on a finished file; a size change means it
        # is not the file the lease describes.
        assert staging_receipts.matching_path(lease) is None


class TestMatchingCaptureStagingPath:
    @pytest.fixture
    def spool(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        from app.core.config import _overlay

        monkeypatch.setitem(_overlay, "staging_dir", tmp_path)

        def build(slot_id: str = "slot-1", data: bytes = b"partial") -> Path:
            path = staging_leases.capture_slot_staging_path(slot_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            _mark_capture_slot(path, slot_id)
            return path

        return build

    def _lease(self, path: Path, slot_id: str = "slot-1", **overrides) -> StagingLease:
        return _lease_for(path, capture_upload_slot_id=slot_id, **overrides)

    def test_matches_a_spool_still_being_written(self, spool) -> None:
        path = spool()
        lease = self._lease(path)
        path.write_bytes(b"more bytes than before")

        # Size and ctime legitimately change while the upload is in flight.
        assert staging_leases._matching_capture_staging_path(lease) == path

    def test_refuses_a_lease_naming_no_slot(self, spool) -> None:
        path = spool()

        assert (
            staging_leases._matching_capture_staging_path(
                _lease_for(path, capture_upload_slot_id=None)
            )
            is None
        )

    def test_refuses_a_lease_with_no_inode_recorded(self, spool) -> None:
        path = spool()

        assert (
            staging_leases._matching_capture_staging_path(self._lease(path, inode=None))
            is None
        )

    def test_refuses_a_path_that_is_not_the_slots_own(
        self, spool, tmp_path: Path
    ) -> None:
        spool()
        elsewhere = tmp_path / "elsewhere.bin"
        elsewhere.write_bytes(b"partial")

        # The path is derived from the slot id, so a lease pointing anywhere
        # else was not written by this slot.
        assert (
            staging_leases._matching_capture_staging_path(
                _lease_for(elsewhere, capture_upload_slot_id="slot-1")
            )
            is None
        )

    def test_refuses_a_spool_that_is_gone(self, spool) -> None:
        path = spool()
        lease = self._lease(path)
        path.unlink()

        assert staging_leases._matching_capture_staging_path(lease) is None

    def test_refuses_a_capture_path_that_is_now_a_directory(self, spool) -> None:
        path = spool()
        lease = self._lease(path)
        path.unlink()
        path.mkdir()

        assert staging_leases._matching_capture_staging_path(lease) is None

    def test_refuses_a_replacement_at_the_slots_path(self, spool) -> None:
        path = spool()
        lease = self._lease(path)
        path.unlink()
        path.write_bytes(b"somebody else's bytes")

        assert staging_leases._matching_capture_staging_path(lease) is None

    def test_refuses_a_spool_with_a_different_recorded_inode(self, spool) -> None:
        path = spool()
        lease = self._lease(path, inode=path.stat().st_ino + 1)

        assert staging_leases._matching_capture_staging_path(lease) is None

    def test_refuses_a_spool_whose_marker_names_another_slot(
        self, spool, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = spool()
        lease = self._lease(path)
        monkeypatch.setattr(
            staging_leases.os,
            "getxattr",
            lambda _p, _n: b"a-different-slot",
            raising=False,
        )

        # The marker survives writes to the owned inode but not a replacement,
        # so a mismatch means this file is not ours even if the inode matches.
        assert staging_leases._matching_capture_staging_path(lease) is None

    def test_accepts_a_spool_whose_marker_names_it(
        self, spool, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = spool()
        lease = self._lease(path)
        monkeypatch.setattr(
            staging_leases.os, "getxattr", lambda _p, _n: b"slot-1", raising=False
        )

        assert staging_leases._matching_capture_staging_path(lease) == path

    def test_falls_back_to_inode_proof_when_xattr_api_is_absent(
        self, spool, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = spool()
        lease = self._lease(path)
        monkeypatch.delattr(staging_leases.os, "getxattr")

        assert staging_leases._matching_capture_staging_path(lease) == path

    @pytest.mark.parametrize(
        "code",
        [
            pytest.param(getattr(errno, "ENOTSUP", 95), id="not-supported"),
            pytest.param(getattr(errno, "ENOSYS", 38), id="not-implemented"),
        ],
    )
    def test_falls_back_to_inode_proof_on_a_filesystem_without_xattrs(
        self, spool, monkeypatch: pytest.MonkeyPatch, code: int
    ) -> None:
        path = spool()
        lease = self._lease(path)

        def unsupported(_path: object, _name: object) -> bytes:
            raise OSError(code, "not supported")

        monkeypatch.setattr(staging_leases.os, "getxattr", unsupported, raising=False)

        # No xattrs is not a reason to stop cleaning up; device and inode still
        # prove ownership.
        assert staging_leases._matching_capture_staging_path(lease) == path

    def test_refuses_when_a_supported_marker_is_missing(
        self, spool, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = spool()
        lease = self._lease(path)

        def missing(_path: object, _name: object) -> bytes:
            raise OSError(errno.ENODATA, "no such attribute")

        monkeypatch.setattr(staging_leases.os, "getxattr", missing, raising=False)

        # Fail closed: a filesystem that supports xattrs and has no marker means
        # this is a replacement, not an owned partial.
        assert staging_leases._matching_capture_staging_path(lease) is None


class TestCaptureSpoolContext:
    def test_closes_descriptor_after_session_expiration(
        self, db_session, make_user, tmp_path, monkeypatch
    ):
        from app.core.config import _overlay
        from app.modules.ingestion import importer
        from app.modules.ingestion.inbox import capture_sessions

        monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
        monkeypatch.setattr(importer, "validate_public_url", lambda _url: None)
        owner = make_user("descriptor-only-capture")
        payload = slot_payload(b"owned bytes")
        _item, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, payload
        )
        slot_id = slots[0].id
        path = staging_leases.prepare_capture_slot_staging(db_session, slot_id=slot_id)
        with Session(db_session.get_bind()) as session:
            context = staging_leases.open_capture_slot_staging(session, slot_id=slot_id)
            with context as target:
                session.expire_all()
                session.close()
                assert target.write(b"owned bytes") == len(b"owned bytes")
        assert target.closed
        assert path.read_bytes() == b"owned bytes"

    def test_refuses_replaced_inode_without_truncating_foreign_bytes(
        self, db_session, make_user, tmp_path, monkeypatch
    ):
        from app.core.config import _overlay
        from app.modules.ingestion import importer
        from app.modules.ingestion.inbox import capture_sessions

        monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
        monkeypatch.setattr(importer, "validate_public_url", lambda _url: None)
        owner = make_user("capture-foreign-inode")
        _item, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, slot_payload(b"owned bytes")
        )
        slot_id = slots[0].id
        path = staging_leases.prepare_capture_slot_staging(db_session, slot_id=slot_id)
        context = staging_leases.open_capture_slot_staging(db_session, slot_id=slot_id)
        original = tmp_path / "original-owned-spool"
        path.rename(original)
        replacement = b"foreign bytes must remain intact"
        path.write_bytes(replacement)
        assert path.stat().st_ino != original.stat().st_ino

        with pytest.raises(
            staging_leases.StagingLeaseError, match="capture_upload_staging_collision"
        ):
            with context:
                raise AssertionError("a replaced inode must never be yielded")

        assert path.read_bytes() == replacement
        assert original.read_bytes() == b""


class TestReceivedDigest:
    """The digest computed as bytes arrived describes them only while the
    staged path is still that very file."""

    @staticmethod
    def _received(session, make_user, make_ingest_request, path: Path):
        from app.db.models import IngestRequestKind

        actor = make_user()
        request = make_ingest_request(actor, kind=IngestRequestKind.UPLOAD)
        staging_leases.create_job_lease(
            session,
            job_id=request.job_id,
            owner_user_id=actor.id,
            path=path,
            size_bytes=path.stat().st_size,
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        session.commit()
        return request.job_id

    def test_an_untouched_file_keeps_the_digest_it_was_received_with(
        self, db_session, make_user, make_ingest_request, tmp_path
    ) -> None:
        path = tmp_path / "part.stl"
        path.write_bytes(b"received bytes")
        job_id = self._received(db_session, make_user, make_ingest_request, path)

        digest = staging_leases.received_digest(db_session, job_id, path)

        assert digest == hashlib.sha256(b"received bytes").hexdigest()

    def test_a_file_rewritten_since_has_no_digest(
        self, db_session, make_user, make_ingest_request, tmp_path
    ) -> None:
        path = tmp_path / "part.stl"
        path.write_bytes(b"received bytes")
        job_id = self._received(db_session, make_user, make_ingest_request, path)
        path.write_bytes(b"different size now")

        assert staging_leases.received_digest(db_session, job_id, path) is None

    def test_a_file_replaced_by_another_of_the_same_size_has_no_digest(
        self, db_session, make_user, make_ingest_request, tmp_path
    ) -> None:
        path = tmp_path / "part.stl"
        path.write_bytes(b"received bytes")
        job_id = self._received(db_session, make_user, make_ingest_request, path)
        replacement = tmp_path / "other.stl"
        replacement.write_bytes(b"replaced bytes")
        replacement.replace(path)

        assert staging_leases.received_digest(db_session, job_id, path) is None

    def test_a_file_that_is_gone_has_no_digest(
        self, db_session, make_user, make_ingest_request, tmp_path
    ) -> None:
        path = tmp_path / "part.stl"
        path.write_bytes(b"received bytes")
        job_id = self._received(db_session, make_user, make_ingest_request, path)
        path.unlink()

        assert staging_leases.received_digest(db_session, job_id, path) is None

    def test_another_path_has_no_digest(
        self, db_session, make_user, make_ingest_request, tmp_path
    ) -> None:
        path = tmp_path / "part.stl"
        path.write_bytes(b"received bytes")
        job_id = self._received(db_session, make_user, make_ingest_request, path)
        other = tmp_path / "copy.stl"
        other.write_bytes(b"received bytes")

        assert staging_leases.received_digest(db_session, job_id, other) is None

    def test_a_job_without_a_lease_has_no_digest(self, db_session, tmp_path) -> None:
        path = tmp_path / "part.stl"
        path.write_bytes(b"received bytes")

        assert staging_leases.received_digest(db_session, "no-such-job", path) is None


class TestOpenJobInput:
    def test_waiting_owner_cancels_promptly(
        self,
        db_session,
        make_user,
        make_ingest_request,
        tmp_path,
    ):
        import time
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        from app.core.cancellation import OperationCancelled
        from app.db.models import IngestRequestKind
        from app.db.session import get_session_factory, override_session_factory

        actor = make_user()
        request = make_ingest_request(actor, kind=IngestRequestKind.UPLOAD)
        path = tmp_path / "wait-owned.stl"
        path.write_bytes(b"waiting input")
        lease = staging_leases.create_job_lease(
            db_session,
            job_id=request.job_id,
            owner_user_id=actor.id,
            path=path,
            size_bytes=path.stat().st_size,
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        db_session.commit()
        factory = get_session_factory()
        waiting, cancelled = Event(), Event()
        first = staging_leases.open_job_input(db_session, request.job_id)

        def checkpoint_waiter():
            waiting.set()
            if cancelled.is_set():
                raise OperationCancelled()

        def waiter():
            override_session_factory(factory)
            with factory.scoped_session() as session:
                custody = staging_leases.open_job_input(
                    session,
                    request.job_id,
                    checkpoint=checkpoint_waiter,
                    acquire_timeout_seconds=5,
                )
            with custody:
                pytest.fail("waiter entered while the first actor owns the inode")

        with ThreadPoolExecutor(max_workers=1) as executor:
            with first:
                running = executor.submit(waiter)
                assert waiting.wait(timeout=2)
                started = time.monotonic()
                cancelled.set()
                with pytest.raises(OperationCancelled):
                    running.result(timeout=2)
                assert time.monotonic() - started < 2
                assert path.read_bytes() == b"waiting input"
            with staging_leases.open_job_input(db_session, request.job_id):
                assert path.read_bytes() == b"waiting input"
        assert db_session.get(StagingLease, lease.id) is not None

    def test_waiting_owner_has_a_finite_acquisition_deadline(
        self,
        db_session,
        make_user,
        make_ingest_request,
        tmp_path,
    ):
        from app.db.models import IngestRequestKind

        actor = make_user()
        request = make_ingest_request(actor, kind=IngestRequestKind.UPLOAD)
        path = tmp_path / "timeout-owned.stl"
        path.write_bytes(b"bounded input")
        staging_leases.create_job_lease(
            db_session,
            job_id=request.job_id,
            owner_user_id=actor.id,
            path=path,
            size_bytes=path.stat().st_size,
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        db_session.commit()
        first = staging_leases.open_job_input(db_session, request.job_id)
        second = staging_leases.open_job_input(
            db_session, request.job_id, acquire_timeout_seconds=0.1
        )

        with first:
            with pytest.raises(staging_leases.StagingLeaseError, match="timed out"):
                with second:
                    pytest.fail("second actor acquired the live input")
        assert path.read_bytes() == b"bounded input"

    @pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
    def test_rejects_invalid_acquisition_timeout(self, db_session, timeout):
        with pytest.raises(ValueError, match="acquisition_timeout"):
            staging_leases.open_job_input(
                db_session, "unregistered-job", acquire_timeout_seconds=timeout
            )


class TestRecoverCaptureStaging:
    def test_staging_recovery_removes_only_what_it_owns(
        self, db_session: Session, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
        owner = build_user(db_session, "staging-recovery", superuser=True)
        data = b"complete upload bytes"
        _, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, slot_payload(data)
        )
        slot = slots[0]

        owned = staging_leases.prepare_capture_slot_staging(db_session, slot_id=slot.id)
        with owned.open("ab") as stream:
            stream.write(b"partial")
        foreign = owned.parent / "foreign.tmp"
        foreign.write_bytes(b"leave me")

        db_session.expire_all()
        with db_session.begin():
            removed = staging_leases.reconcile_capture_staging(db_session)

        assert removed == 1
        assert not owned.exists()
        assert foreign.read_bytes() == b"leave me"

    def test_capture_staging_recovery_preserves_replaced_path(
        self, db_session: Session, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
        owner = build_user(db_session, "staging-replaced", superuser=True)
        _, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, slot_payload(b"upload bytes")
        )
        slot = slots[0]
        owned = staging_leases.prepare_capture_slot_staging(db_session, slot_id=slot.id)
        owned.unlink()
        owned.write_bytes(b"foreign replacement")

        db_session.expire_all()
        with db_session.begin():
            removed = staging_leases.reconcile_capture_staging(db_session)

        assert removed == 0
        assert owned.read_bytes() == b"foreign replacement"


class TestCaptureStagingLeaseEdges:
    def test_stream_staging_preserves_declared_bytes(
        self, db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
        owner = build_user(db_session, "staging-stream", superuser=True)
        data = b"streamed payload"
        _, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, slot_payload(data)
        )
        slot = slots[0]
        path = staging_leases.prepare_capture_slot_staging(db_session, slot_id=slot.id)

        staged, size, digest = staging_leases.stage_capture_slot_stream(
            db_session,
            slot_id=slot.id,
            stream=BytesIO(data),
            max_bytes=len(data),
        )

        assert staged == path
        assert size == len(data)
        assert digest == hashlib.sha256(data).hexdigest()
        assert path.read_bytes() == data

    def test_stream_staging_rejects_an_oversizedslot_payload(
        self, db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
        owner = build_user(db_session, "staging-too-large", superuser=True)
        data = b"too large"
        _, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, slot_payload(data)
        )
        slot = slots[0]
        staging_leases.prepare_capture_slot_staging(db_session, slot_id=slot.id)

        from printstash_core.files import UploadTooLarge

        with pytest.raises(UploadTooLarge, match="upload_too_large"):
            staging_leases.stage_capture_slot_stream(
                db_session,
                slot_id=slot.id,
                stream=BytesIO(data),
                max_bytes=len(data) - 1,
            )

        assert staging_leases.capture_slot_staging_path(slot.id).exists()

    def test_prepare_rejects_a_lease_with_an_invalid_path(
        self, db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
        owner = build_user(db_session, "staging-invalid-path", superuser=True)
        _, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, slot_payload(b"payload")
        )
        lease = db_session.exec(
            select(StagingLease).where(
                StagingLease.capture_upload_slot_id == slots[0].id
            )
        ).one()
        lease.path = str(tmp_path / "unexpected.upload")
        db_session.add(lease)
        db_session.commit()

        with pytest.raises(
            staging_leases.StagingLeaseError,
            match="capture_upload_staging_path_invalid",
        ):
            staging_leases.prepare_capture_slot_staging(db_session, slot_id=slots[0].id)

    def test_open_staging_rejects_a_path_mismatch(
        self, db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
        owner = build_user(db_session, "staging-open-mismatch", superuser=True)
        _, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, slot_payload(b"payload")
        )
        slot = slots[0]
        staging_leases.prepare_capture_slot_staging(db_session, slot_id=slot.id)
        lease = db_session.exec(
            select(StagingLease).where(StagingLease.capture_upload_slot_id == slot.id)
        ).one()
        lease.path = str(tmp_path / "not-the-slot.upload")
        db_session.add(lease)
        db_session.commit()

        with pytest.raises(
            staging_leases.StagingLeaseError,
            match="capture_upload_staging_collision",
        ):
            with staging_leases.open_capture_slot_staging(db_session, slot_id=slot.id):
                pass

    def test_review_creation_rejects_a_missing_inbox_item(
        self, db_session: Session, tmp_path: Path
    ) -> None:
        path = tmp_path / "missing-inbox.stl"
        path.write_bytes(b"payload")

        with pytest.raises(
            staging_leases.StagingLeaseError, match="inbox item does not exist"
        ):
            staging_leases.create_review_lease(
                db_session,
                inbox_item_id=999_999,
                owner_user_id=None,
                path=path,
                size_bytes=path.stat().st_size,
                sha256="a" * 64,
            )

    def test_review_creation_rejects_a_non_regular_path(
        self, db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "staging_dir", tmp_path / "staging")
        owner = build_user(db_session, "staging-review-directory", superuser=True)
        row, _slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, slot_payload(b"payload")
        )
        directory = tmp_path / "not-a-file"
        directory.mkdir()

        with pytest.raises(
            staging_leases.StagingLeaseError,
            match="staged path identity does not match receipt",
        ):
            staging_leases.create_review_lease(
                db_session,
                inbox_item_id=row.id,
                owner_user_id=owner.id,
                path=directory,
                size_bytes=0,
                sha256="b" * 64,
            )

    def test_a_captured_file_waits_for_the_whole_review_period(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "staging_review_lease_days", 45)
        owner = build_user(db_session, "staging-review-length", superuser=True)
        before = datetime.now(timezone.utc)

        _row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, slot_payload(b"payload")
        )

        lease = db_session.exec(
            select(StagingLease).where(
                StagingLease.capture_upload_slot_id == slots[0].id
            )
        ).one()
        assert lease.expires_at.replace(tzinfo=timezone.utc) >= before + timedelta(
            days=45
        )

    def test_review_lease_renews_until_the_review_deadline(
        self, db_session: Session, tmp_path: Path
    ) -> None:
        owner = build_user(db_session, "staging-renew-review", superuser=True)
        row, _slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, slot_payload(b"payload")
        )
        path = tmp_path / "review.stl"
        path.write_bytes(b"payload")
        lease = staging_leases.create_review_lease(
            db_session,
            inbox_item_id=row.id,
            owner_user_id=owner.id,
            path=path,
            size_bytes=path.stat().st_size,
            sha256="c" * 64,
        )
        now = datetime(2026, 1, 2, tzinfo=timezone.utc)

        renewed = staging_leases.renew_review_lease(
            db_session, inbox_item_id=row.id, now=now
        )

        assert renewed.id == lease.id
        assert renewed.expires_at == now + timedelta(
            days=settings.staging_review_lease_days
        )

    def test_job_lease_renews_for_every_capture_slot(
        self, db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
        owner = build_user(db_session, "staging-renew-job", superuser=True)
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, slot_payload(b"payload")
        )
        job = build_job(db_session, kind=JobKind.INGESTION_INBOX_IMPORT, owner=owner)
        staging_leases.transfer_capture_slots_to_job(
            db_session, inbox_item_id=row.id, job_id=job.id
        )
        now = datetime(2026, 1, 3, tzinfo=timezone.utc)

        renewed = staging_leases.renew_job_lease(db_session, job_id=job.id, now=now)

        assert renewed.job_id == job.id
        assert renewed.expires_at == now + timedelta(
            hours=settings.staging_import_lease_hours
        )
        assert db_session.exec(
            select(StagingLease).where(StagingLease.job_id == job.id)
        ).all()
