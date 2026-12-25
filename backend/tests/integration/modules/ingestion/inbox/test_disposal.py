"""An expired capture leaves nothing behind in the staging directory.

A browser upload that never finishes leaves a partial file and a lease. When the
lease expires, pruning removes both together with the slot: a partial without its
lease is a file nothing will ever clean up.
"""

from __future__ import annotations

from pathlib import Path

from sqlmodel import Session, select

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import CaptureUploadSlot, StagingLease
from app.modules.ingestion import staging_leases
from app.modules.ingestion.inbox import capture_sessions, disposal
from tests.factories import build_user
from tests.integration.api.v1.inbox.conftest import slot_payload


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
