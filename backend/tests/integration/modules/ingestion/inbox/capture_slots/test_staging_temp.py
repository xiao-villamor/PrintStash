"""Setting up the owned temp file must not get in the way of the upload.

A slot's upload writes into a file prepared under its lease. After that setup a real
upload still publishes, and it takes the temp file with it. A recovery that left the
slot unusable would be safe and useless.
"""

from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path

from sqlmodel import Session

from app.core.config import _overlay
from app.db.models import CaptureUploadSlotState
from app.modules.ingestion import staging_leases
from app.modules.ingestion.inbox import capture_sessions, capture_slots
from app.schemas.inbox import CaptureUploadSlotsCreate
from tests.factories import build_user


def _payload(data: bytes) -> CaptureUploadSlotsCreate:
    return CaptureUploadSlotsCreate.model_validate(
        {
            "source_url": "https://makerworld.com/en/models/1234-widget",
            "capture_source": {
                "provider": "makerworld",
                "canonical_url": "https://makerworld.com/en/models/1234-widget",
                "source_item_id": "1234",
                "source_revision": None,
                "adapter_version": "test",
                "fields": {},
                "tags": [],
            },
            "files": [
                {
                    "id": "widget.3mf",
                    "filename": "widget.3mf",
                    "media_type": "application/octet-stream",
                    "size_bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            ],
        }
    )


class TestUploadCaptureSlot:
    def test_capture_upload_still_publishes_after_owned_temp_setup(
        self, db_session: Session, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
        owner = build_user(db_session, "staging-success", superuser=True)
        data = b"upload bytes"
        _, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _payload(data)
        )
        slot = slots[0]

        uploaded = capture_slots.upload_capture_slot(
            db_session,
            slot,
            stream=BytesIO(data),
            media_type="application/octet-stream",
        )

        assert uploaded.state == CaptureUploadSlotState.UPLOADED
        assert not staging_leases.capture_slot_staging_path(slot.id).exists()
