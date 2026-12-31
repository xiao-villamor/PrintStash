"""An expired capture leaves nothing behind, in staging or in storage.

A browser upload that never finishes leaves a partial file and a lease. When the
lease expires, pruning removes both together with the slot: a partial without its
lease is a file nothing will ever clean up. A slot without its lease is as bad: the
capture can then be neither expired nor dismissed, and what it uploaded stays in
storage with no owner. Startup and an administrator prune leases of every kind, so
neither may take one that a capture still needs.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from io import BytesIO
from pathlib import Path

import pytest
from sqlalchemy import delete
from sqlmodel import Session, select

from app.core.config import _overlay
from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import (
    CaptureUploadSlot,
    InboxItem,
    InboxItemState,
    StagingLease,
)
from app.modules.ingestion import staging_cleanup, staging_leases
from app.modules.ingestion.inbox import capture_sessions, capture_slots, disposal
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_deletion import process_storage_delete_intents
from tests.factories import build_user
from tests.integration.api.v1.inbox.conftest import slot_payload

type ExpiredCapture = Callable[..., tuple[InboxItem, CaptureUploadSlot]]


@pytest.fixture
def expired_capture(
    db_session: Session,
    local_storage: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> ExpiredCapture:
    """A capture nobody finished, past its review period."""
    monkeypatch.setitem(_overlay, "staging_dir", tmp_path / "staging")

    def make(progress: str) -> tuple[InboxItem, CaptureUploadSlot]:
        data = b"upload bytes"
        owner = build_user(db_session, "staging-expiry", superuser=True)
        item, (slot,) = capture_sessions.create_capture_upload_slots(
            db_session, owner, slot_payload(data)
        )
        if progress == "lost":
            staging_leases.prepare_capture_slot_staging(
                db_session, slot_id=slot.id
            ).unlink()
        elif progress == "uploaded":
            capture_slots.upload_capture_slot(
                db_session, slot, stream=BytesIO(data), media_type=slot.media_type
            )
        lease = db_session.exec(
            select(StagingLease).where(StagingLease.capture_upload_slot_id == slot.id)
        ).one()
        lease.expires_at = utcnow() - timedelta(seconds=1)
        db_session.commit()
        return item, slot

    return make


class TestPruneExpired:
    def test_expired_capture_slot_prune_removes_owned_partial(
        self, db_session: Session, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
        owner = build_user(db_session, "staging-expiry", superuser=True)
        _, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, slot_payload(b"upload bytes")
        )
        slot = slots[0]
        slot_id = slot.id
        owned = staging_leases.prepare_capture_slot_staging(db_session, slot_id=slot_id)
        with owned.open("ab") as stream:
            stream.write(b"partial")
        lease = db_session.exec(
            select(StagingLease).where(StagingLease.capture_upload_slot_id == slot_id)
        ).one()
        lease.expires_at = utcnow()
        db_session.commit()

        assert disposal.prune_expired_browser_leases() == 1
        assert not owned.exists()
        assert db_session.get(CaptureUploadSlot, slot_id) is None

    @pytest.mark.parametrize("progress", ["declared", "lost", "uploaded"])
    @pytest.mark.parametrize("pruned_before", [False, True])
    def test_an_expired_capture_ends_with_nothing_owned(
        self,
        db_session: Session,
        expired_capture: ExpiredCapture,
        progress: str,
        pruned_before: bool,
    ) -> None:
        item, slot = expired_capture(progress)
        item_id, slot_id, key = item.id, slot.id, slot.storage_key
        if pruned_before:
            staging_cleanup.prune_expired(db_session)
            db_session.commit()

        assert disposal.prune_expired_browser_leases() == 1

        db_session.expire_all()
        ended = db_session.get(InboxItem, item_id)
        assert ended is not None
        assert (ended.state, ended.error_code) == (
            InboxItemState.FAILED,
            "staging_expired",
        )
        assert db_session.get(CaptureUploadSlot, slot_id) is None
        assert db_session.exec(select(StagingLease)).all() == []
        assert key is not None
        assert not get_backend().exists(key)

    def test_a_capture_is_kept_while_its_partial_cannot_be_read(
        self,
        db_session: Session,
        expired_capture: ExpiredCapture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        item, slot = expired_capture("lost")
        item_id, slot_id = item.id, slot.id

        def deny_lstat(_path: Path) -> object:
            raise PermissionError("staging unavailable")

        with monkeypatch.context() as unreadable:
            unreadable.setattr(Path, "lstat", deny_lstat)
            assert disposal.prune_expired_browser_leases() == 0

        db_session.expire_all()
        kept = db_session.get(InboxItem, item_id)
        assert kept is not None
        assert kept.state == InboxItemState.CAPTURED
        assert db_session.get(CaptureUploadSlot, slot_id) is not None
        assert len(db_session.exec(select(StagingLease)).all()) == 1

    def test_a_capture_whose_partial_is_gone_can_be_dismissed(
        self, db_session: Session, expired_capture: ExpiredCapture
    ) -> None:
        item, slot = expired_capture("lost")
        slot_id = slot.id

        disposal.dismiss(db_session, item)

        assert item.state == InboxItemState.DISMISSED
        assert db_session.get(CaptureUploadSlot, slot_id) is None

    @pytest.mark.parametrize("progress", ["declared", "uploaded"])
    def test_a_capture_that_already_lost_its_lease_can_be_dismissed(
        self, db_session: Session, expired_capture: ExpiredCapture, progress: str
    ) -> None:
        item, slot = expired_capture(progress)
        slot_id, key = slot.id, slot.storage_key
        db_session.exec(delete(StagingLease))
        db_session.commit()

        disposal.dismiss(db_session, item)
        process_storage_delete_intents()

        assert item.state == InboxItemState.DISMISSED
        assert db_session.get(CaptureUploadSlot, slot_id) is None
        assert key is not None
        assert not get_backend().exists(key)

    def test_a_capture_without_a_lease_keeps_a_partial_it_cannot_prove(
        self, db_session: Session, expired_capture: ExpiredCapture
    ) -> None:
        item, slot = expired_capture("declared")
        path = staging_leases.capture_slot_staging_path(slot.id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"whose is this")
        db_session.exec(delete(StagingLease))
        db_session.commit()

        with pytest.raises(OperationError, match="staging_cleanup_failed"):
            disposal.dismiss(db_session, item)

        assert path.read_bytes() == b"whose is this"
