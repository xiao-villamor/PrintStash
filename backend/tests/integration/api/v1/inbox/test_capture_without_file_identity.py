"""Browser captures on storage that cannot prove a file's identity.

FUSE volumes (Unraid user shares, mergerfs, Docker Desktop's virtiofs) and
network mounts do not keep a file's device, inode and ctime stable enough to
prove which object PrintStash wrote. The storage probe reports
`ObjectIdentity.NONE` for them, so a creation receipt never matches again.

Capture cleanup used to demand that match before releasing anything. On those
volumes every delete, cancellation and expiry of a Pending Import failed with
`409 staging_cleanup_failed`, and completed imports left their uploaded bytes
behind, while capture and import kept working (#681).

On such storage, cleanup now queues guarded deletion: the delete worker moves
the exact key into a quarantine and unlinks it only if its size and declared
SHA-256 still match. Bytes that changed in the meantime are retained. Storage
with stable identity keeps the receipt-verified path.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlmodel import Session, col, select

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import (
    CaptureUploadSlot,
    CaptureUploadSlotState,
    InboxItem,
    InboxItemState,
    StagingLease,
    StorageDeleteIntent,
)
from app.modules.ingestion.inbox import disposal
from app.modules.ingestion.staging_leases import capture_slot_staging_path
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_deletion import process_storage_delete_intents
from tests.factories.capture import DEFAULT_SOURCE_URL, capture_source
from tests.factories.content import three_mf, zip_bytes

OCTET = {"content-type": "application/octet-stream"}


@pytest.fixture
def staging(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setitem(_overlay, "staging_dir", tmp_path / "capture-staging")
    (tmp_path / "capture-staging").mkdir()
    return tmp_path / "capture-staging"


def _png(color: str) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(buffer, "PNG")
    return buffer.getvalue()


def _declaration(file_id: str, filename: str, data: bytes, media_type: str) -> dict:
    return {
        "id": file_id,
        "filename": filename,
        "media_type": media_type,
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _capture_for_review(
    client: TestClient,
    headers: dict[str, str],
    *,
    request_key: str,
    files: dict[str, bytes],
    gallery: tuple[bytes, ...] = (),
) -> int:
    """Capture the way the current extension does: session, files, gallery."""
    started = client.post(
        "/api/v1/inbox/capture-sessions",
        headers=headers,
        json={
            "request_key": request_key,
            "source_url": DEFAULT_SOURCE_URL,
            "capture_source": capture_source(),
            "files": [
                {"id": file_id, "name": file_id, "file_type": "other"}
                for file_id in files
            ],
            **(
                {
                    "gallery": [
                        {"id": hashlib.sha256(image).hexdigest(), "name": f"{i}.png"}
                        for i, image in enumerate(gallery)
                    ]
                }
                if gallery
                else {}
            ),
        },
    )
    assert started.status_code == 201, started.text
    item_id = started.json()["item"]["id"]
    for file_id, data in files.items():
        declared = client.post(
            f"/api/v1/inbox/{item_id}/capture-files",
            headers=headers,
            json=_declaration(file_id, file_id, data, "application/octet-stream"),
        )
        assert declared.status_code == 201, declared.text
        uploaded = client.put(
            f"/api/v1/inbox/capture-upload-slots/{declared.json()['id']}",
            headers={**headers, **OCTET},
            content=data,
        )
        assert uploaded.status_code == 200, uploaded.text
    for position, image in enumerate(gallery):
        declared = client.post(
            f"/api/v1/inbox/{item_id}/capture-images/{position}",
            headers=headers,
            json={
                **_declaration(
                    hashlib.sha256(image).hexdigest(),
                    f"{position}.png",
                    image,
                    "image/png",
                ),
            },
        )
        assert declared.status_code == 201, declared.text
        uploaded = client.put(
            f"/api/v1/inbox/capture-upload-slots/{declared.json()['id']}",
            headers={**headers, "content-type": "image/png"},
            content=image,
        )
        assert uploaded.status_code == 200, uploaded.text
    finalized = client.post(
        f"/api/v1/inbox/{item_id}/capture-upload-finalize", headers=headers
    )
    assert finalized.status_code == 200, finalized.text
    assert finalized.json()["state"] == "review"
    return item_id


def _stored_objects(db_session: Session, item_id: int) -> dict[str, str]:
    """Each uploaded slot's storage key and declared SHA-256."""
    db_session.expire_all()
    slots = db_session.exec(
        select(CaptureUploadSlot).where(CaptureUploadSlot.inbox_item_id == item_id)
    ).all()
    stored = {
        slot.storage_key: slot.sha256
        for slot in slots
        if slot.state == CaptureUploadSlotState.UPLOADED and slot.storage_key
    }
    assert stored and all(Path(key).is_file() for key in stored)
    return stored


def _deletions(db_session: Session, keys) -> dict[str, StorageDeleteIntent]:
    db_session.expire_all()
    intents = db_session.exec(
        select(StorageDeleteIntent).where(col(StorageDeleteIntent.key).in_(list(keys)))
    ).all()
    return {intent.key: intent for intent in intents}


def _assert_reclaimed(db_session: Session, stored: dict[str, str]) -> None:
    """Every uploaded object was deleted by a guarded, hash-checked intent."""
    queued = _deletions(db_session, stored)
    assert {
        key: (intent.authorization_mode, intent.sha256)
        for key, intent in queued.items()
    } == {key: ("guarded", sha256) for key, sha256 in stored.items()}

    # Expiry runs the delete worker itself; a request leaves it to the worker.
    process_storage_delete_intents()

    assert {
        key: (intent.status, intent.last_error)
        for key, intent in _deletions(db_session, stored).items()
    } == {key: ("completed", None) for key in stored}
    for key in stored:
        assert not Path(key).exists()
        # The quarantine is unlinked too; nothing is retained for recovery.
        assert not list(Path(key).parent.glob(".printstash-reclaim-*"))


def _assert_dismissed(db_session: Session, item_id: int) -> None:
    db_session.expire_all()
    row = db_session.get(InboxItem, item_id)
    assert row is not None
    assert row.state == InboxItemState.DISMISSED
    assert (
        db_session.exec(
            select(CaptureUploadSlot).where(CaptureUploadSlot.inbox_item_id == item_id)
        ).all()
        == []
    )


class TestDeletingACapture:
    def test_deletes_a_reviewed_capture_with_its_uploads(
        self,
        client: TestClient,
        db_session: Session,
        user_headers,
        staging,
        storage_without_file_identity,
        unsigned_filesystem_identities,
    ) -> None:
        # The reporter's shape: a MakerWorld package, gallery images and
        # identities above the signed 64-bit range on a FUSE-class volume.
        headers = user_headers("no-identity-review")
        item_id = _capture_for_review(
            client,
            headers,
            request_key="review-delete",
            files={"plate.3mf": three_mf(), "clips.3mf": three_mf() + b"\0"},
            gallery=(_png("red"), _png("green")),
        )
        stored = _stored_objects(db_session, item_id)
        assert len(stored) == 4

        deleted = client.delete(f"/api/v1/inbox/{item_id}", headers=headers)

        assert deleted.status_code == 204, deleted.text
        _assert_dismissed(db_session, item_id)
        _assert_reclaimed(db_session, stored)

    def test_cancels_an_unfinished_capture_with_a_partial_upload(
        self,
        client: TestClient,
        db_session: Session,
        user_headers,
        staging,
        storage_without_file_identity,
    ) -> None:
        headers = user_headers("no-identity-cancel")
        whole, partial = b"whole-file-bytes", b"0123456789abcdef"
        created = client.post(
            "/api/v1/inbox/capture-upload-slots",
            headers=headers,
            json={
                "source_url": DEFAULT_SOURCE_URL,
                "capture_source": capture_source(),
                "files": [
                    _declaration(
                        "whole.stl", "whole.stl", whole, OCTET["content-type"]
                    ),
                    _declaration(
                        "partial.stl", "partial.stl", partial, OCTET["content-type"]
                    ),
                ],
            },
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["item"]["id"]
        slot_ids = {
            slot["source_file_id"]: slot["id"] for slot in created.json()["slots"]
        }
        uploaded = client.put(
            f"/api/v1/inbox/capture-upload-slots/{slot_ids['whole.stl']}",
            headers={**headers, **OCTET},
            content=whole,
        )
        assert uploaded.status_code == 200, uploaded.text
        part = client.put(
            f"/api/v1/inbox/capture-upload-slots/{slot_ids['partial.stl']}/parts/0",
            headers={**headers, **OCTET},
            content=partial[:8],
        )
        assert part.status_code == 200, part.text
        spool = capture_slot_staging_path(slot_ids["partial.stl"])
        assert spool.is_file()
        stored = _stored_objects(db_session, item_id)
        whole_slot = db_session.get(CaptureUploadSlot, slot_ids["whole.stl"])
        assert whole_slot is not None
        assert list(stored) == [whole_slot.storage_key]

        canceled = client.delete(
            f"/api/v1/inbox/{item_id}/capture-upload", headers=headers
        )

        assert canceled.status_code == 204, canceled.text
        assert not spool.exists()
        db_session.expire_all()
        assert db_session.exec(select(StagingLease)).all() == []
        _assert_reclaimed(db_session, stored)

    def test_deletes_a_capture_whose_import_failed(
        self,
        client: TestClient,
        db_session: Session,
        user_headers,
        staging,
        work_engine,
        storage_without_file_identity,
    ) -> None:
        from tests.factories.content import binary_stl

        headers = user_headers("no-identity-failed", is_superuser=True)
        unsafe = zip_bytes({"../outside.stl": binary_stl()})
        item_id = _capture_for_review(
            client, headers, request_key="failed-import", files={"unsafe.zip": unsafe}
        )
        stored = _stored_objects(db_session, item_id)
        imported = client.post(
            f"/api/v1/inbox/{item_id}/import",
            headers=headers,
            json={"selected_ids": ["unsafe.zip"]},
        )
        assert imported.status_code == 200, imported.text
        work_engine.drain()
        failed = client.get(f"/api/v1/inbox/{item_id}", headers=headers).json()
        assert failed["state"] == "failed", failed

        deleted = client.delete(f"/api/v1/inbox/{item_id}", headers=headers)

        assert deleted.status_code == 204, deleted.text
        _assert_dismissed(db_session, item_id)
        _assert_reclaimed(db_session, stored)

    def test_retains_bytes_that_changed_after_the_delete(
        self,
        client: TestClient,
        db_session: Session,
        user_headers,
        staging,
        storage_without_file_identity,
    ) -> None:
        # Without file identity only the content proves ownership. A same-size
        # object with other bytes at the key is not PrintStash's to remove.
        headers = user_headers("no-identity-replaced")
        original = b"captured-bytes!!"
        item_id = _capture_for_review(
            client, headers, request_key="replaced", files={"part.stl": original}
        )
        [key] = _stored_objects(db_session, item_id)
        deleted = client.delete(f"/api/v1/inbox/{item_id}", headers=headers)
        assert deleted.status_code == 204, deleted.text
        foreign = b"someone-else!!!!"
        assert len(foreign) == len(original)
        Path(key).unlink()
        Path(key).write_bytes(foreign)

        result = process_storage_delete_intents()

        assert (result.completed, result.blocked) == (0, 1)
        assert _deletions(db_session, [key])[key].status == "blocked"
        assert Path(key).read_bytes() == foreign
        assert not list(Path(key).parent.glob(".printstash-reclaim-*"))


class TestImportingACapture:
    def test_reclaims_the_uploaded_files_once_the_import_completes(
        self,
        client: TestClient,
        db_session: Session,
        user_headers,
        staging,
        work_engine,
        storage_without_file_identity,
        unsigned_filesystem_identities,
    ) -> None:
        headers = user_headers("no-identity-import", is_superuser=True)
        package = three_mf()
        item_id = _capture_for_review(
            client,
            headers,
            request_key="import",
            files={"plate.3mf": package},
            gallery=(_png("blue"),),
        )
        stored = _stored_objects(db_session, item_id)

        imported = client.post(
            f"/api/v1/inbox/{item_id}/import",
            headers=headers,
            json={"selected_ids": ["plate.3mf"]},
        )
        assert imported.status_code == 200, imported.text
        work_engine.drain()

        receipt = client.get(f"/api/v1/inbox/{item_id}", headers=headers).json()
        assert (receipt["state"], receipt["error_code"]) == ("completed", None)
        _assert_reclaimed(db_session, stored)
        # Reclaiming the upload never touches the library copy, even when
        # publication linked the same bytes into the vault.
        [result] = receipt["results"]
        library = client.get(
            f"/api/v1/files/{result['file_id']}/download", headers=headers
        )
        assert library.status_code == 200, library.text
        assert library.content == package


class TestExpiringACapture:
    def test_releases_an_expired_review_capture(
        self,
        client: TestClient,
        db_session: Session,
        user_headers,
        staging,
        storage_without_file_identity,
    ) -> None:
        headers = user_headers("no-identity-expiry")
        item_id = _capture_for_review(
            client, headers, request_key="expiry", files={"part.stl": b"expiring-bytes"}
        )
        stored = _stored_objects(db_session, item_id)
        for lease in db_session.exec(select(StagingLease)).all():
            lease.expires_at = utcnow() - timedelta(seconds=1)
            db_session.add(lease)
        db_session.commit()

        assert disposal.prune_expired_browser_leases() == 1

        db_session.expire_all()
        row = db_session.get(InboxItem, item_id)
        assert row is not None
        assert (row.state, row.error_code) == (InboxItemState.FAILED, "staging_expired")
        _assert_reclaimed(db_session, stored)


class TestStorageWithFileIdentity:
    def test_keeps_receipt_verified_deletion(
        self,
        client: TestClient,
        db_session: Session,
        user_headers,
        staging,
        local_storage,
    ) -> None:
        headers = user_headers("stable-identity-review")
        item_id = _capture_for_review(
            client, headers, request_key="stable", files={"part.stl": b"stable-bytes"}
        )
        stored = _stored_objects(db_session, item_id)

        deleted = client.delete(f"/api/v1/inbox/{item_id}", headers=headers)

        assert deleted.status_code == 204, deleted.text
        assert {
            intent.authorization_mode
            for intent in _deletions(db_session, stored).values()
        } == {"verified"}
        assert process_storage_delete_intents().completed == len(stored)
        assert not any(Path(key).exists() for key in stored)

    def test_logs_why_a_refused_cleanup_kept_the_capture(
        self,
        client: TestClient,
        db_session: Session,
        user_headers,
        staging,
        local_storage,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        # The reporter's refusal left nothing in the log. Name the reason.
        headers = user_headers("stable-identity-refused")
        item_id = _capture_for_review(
            client, headers, request_key="refused", files={"part.stl": b"changed-bytes"}
        )
        [key] = _stored_objects(db_session, item_id)
        # A metadata change moves ctime, so the receipt no longer matches.
        os.chmod(key, 0o600)

        with caplog.at_level(logging.WARNING, logger="app.modules.ingestion.inbox"):
            deleted = client.delete(f"/api/v1/inbox/{item_id}", headers=headers)

        assert deleted.status_code == 409, deleted.text
        assert deleted.json()["detail"] == "staging_cleanup_failed"
        assert Path(key).is_file()
        assert (
            f"capture upload cleanup refused inbox_item_id={item_id} "
            "reason=capture upload receipt no longer matches"
        ) in caplog.text
        assert get_backend().capabilities.object_identity.value == "inode"


def _abandoned_transfer(
    client: TestClient, headers: dict[str, str], *, request_key: str, data: bytes | None
) -> int:
    """A session the extension left behind, with one uploaded file or none."""
    started = client.post(
        "/api/v1/inbox/capture-sessions",
        headers=headers,
        json={
            "request_key": request_key,
            "on_ready": "review",
            "source_url": DEFAULT_SOURCE_URL,
            "capture_source": capture_source(),
            "files": [
                {"id": "plate.3mf", "name": "plate.3mf", "file_type": "other"},
                {"id": "clips.3mf", "name": "clips.3mf", "file_type": "other"},
            ],
        },
    )
    assert started.status_code == 201, started.text
    item_id = started.json()["item"]["id"]
    if data is not None:
        declared = client.post(
            f"/api/v1/inbox/{item_id}/capture-files",
            headers=headers,
            json=_declaration("plate.3mf", "plate.3mf", data, OCTET["content-type"]),
        )
        assert declared.status_code == 201, declared.text
        uploaded = client.put(
            f"/api/v1/inbox/capture-upload-slots/{declared.json()['id']}",
            headers={**headers, **OCTET},
            content=data,
        )
        assert uploaded.status_code == 200, uploaded.text
    return item_id


class TestReplacingAnAbandonedCapture:
    """The extension's recovery paths after a failed import (#768) on this storage."""

    def test_a_new_capture_reclaims_the_abandoned_upload(
        self,
        client: TestClient,
        db_session: Session,
        user_headers,
        staging,
        storage_without_file_identity,
        unsigned_filesystem_identities,
    ) -> None:
        headers = user_headers("no-identity-supersede")
        abandoned = _abandoned_transfer(
            client, headers, request_key="abandoned", data=three_mf()
        )
        stored = _stored_objects(db_session, abandoned)

        # The user attaches a downloaded file: a new session for the same source.
        replacement = client.post(
            "/api/v1/inbox/capture-sessions",
            headers=headers,
            json={
                "request_key": "manual-attach",
                "on_ready": "review",
                "source_url": DEFAULT_SOURCE_URL,
                "capture_source": capture_source(),
                "files": [
                    {"id": "manual.3mf", "name": "manual.3mf", "file_type": "other"}
                ],
            },
        )

        assert replacement.status_code == 201, replacement.text
        assert replacement.json()["item"]["id"] != abandoned
        _assert_dismissed(db_session, abandoned)
        _assert_reclaimed(db_session, stored)

    def test_the_extension_releases_a_capture_that_received_nothing(
        self,
        client: TestClient,
        db_session: Session,
        user_headers,
        staging,
        storage_without_file_identity,
    ) -> None:
        headers = user_headers("no-identity-release")
        item_id = _abandoned_transfer(client, headers, request_key="empty", data=None)

        released = client.delete(
            f"/api/v1/inbox/{item_id}/capture-upload", headers=headers
        )

        assert released.status_code == 204, released.text
        _assert_dismissed(db_session, item_id)
