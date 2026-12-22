"""Capture-upload slots: the receipts that keep browser-uploaded bytes accounted for.

A browser capture uploads its files one at a time into per-file *slots*, and every slot's
bytes are owned by a storage receipt and a staging lease. That ownership is what this file
defends, because the failure it prevents is silent: bytes that are written but owned by
nothing are bytes nothing will ever delete, and bytes deleted without their receipt are
somebody's model gone.

So the rules asserted here are all about who owns what, and when. A slot is owner-scoped
and its upload is idempotent by content hash. A dismiss enqueues a delete *intent* before
committing, and keeps the bytes if it cannot. A failed cover write rolls back to a lease
that still points at the same object. A restart reconciles a published object that never
got its receipt. None of these are reachable through the router — they are the service's
own transaction boundaries — so they live here rather than in the API mirror.
"""

from __future__ import annotations

import hashlib
import io
import json
import uuid
from datetime import timedelta
from io import BytesIO
from typing import cast
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlmodel import Session, select
from starlette.requests import ClientDisconnect, Request

from app.api.command_actor import CommandActor
from app.api.v1 import inbox as inbox_api
from app.core.config import _overlay, settings
from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import (
    CaptureUploadSlot,
    CaptureUploadSlotState,
    InboxItem,
    InboxItemResult,
    InboxItemResultState,
    InboxItemState,
    Job,
    JobKind,
    ModelProvenanceSource,
    StagingLease,
    StorageDeleteIntent,
    User,
)
from app.db.session import get_session_factory
from app.modules.identity.auth import create_access_token
from app.modules.ingestion import importer, staging_leases
from app.modules.ingestion.inbox import (
    access,
    batch_import,
    capture_sessions,
    capture_slots,
    completion,
    disposal,
    resolution,
    review,
    stored_data,
    views,
)
from app.modules.ingestion.inbox import jobs as inbox_jobs
from app.modules.library import source_covers
from app.modules.storage.storage_backend.contracts import (
    StorageBackend,
)
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_deletion import (
    enqueue_prevalidated_receipt,
    process_storage_delete_intents,
)
from app.modules.storage.storage_ownership import provider_ref_for_backend
from app.modules.work.jobs import jobs
from app.modules.work.jobs import jobs as registry
from app.runtime.engine.inline import InlineJobEngine
from app.schemas.inbox import CaptureUploadSlotsCreate, InboxImportRequest
from tests.factories import build_job, build_model, build_user


@pytest.fixture(autouse=True)
def _isolate_capture_slot_lifecycle_rows(db_session: Session) -> None:
    """The shared SQLite reset predates capture slots; avoid reused inbox IDs."""
    db_session.exec(delete(StorageDeleteIntent))
    db_session.exec(delete(StagingLease))
    db_session.exec(delete(CaptureUploadSlot))
    db_session.commit()


def _capture_source(
    *,
    provider: str = "makerworld",
    canonical_url: str = "https://makerworld.com/en/models/1234-widget",
) -> dict:
    return {
        "provider": provider,
        "canonical_url": canonical_url,
        "source_item_id": "1234",
        "source_revision": None,
        "adapter_version": "extension-v1",
        "fields": {"title": {"value": "Widget", "origin": "confirmed"}},
        "tags": [],
    }


def _headers(session: Session, username: str, *, admin: bool = False) -> dict[str, str]:
    user = build_user(
        session, username=username, password="Password123", active=True, superuser=admin
    )
    return {
        "Authorization": f"Bearer {create_access_token(user.id, user.username, scope='admin' if admin else 'write')}"
    }


def _slot_payload(data: bytes = b"slot-owned") -> CaptureUploadSlotsCreate:
    return CaptureUploadSlotsCreate.model_validate(
        {
            "source_url": "https://makerworld.com/en/models/1234-widget",
            "capture_source": _capture_source(),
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


def _upload(session, slot, data: bytes = b"slot-owned"):
    """Upload *data* into *slot*. Defaults to the same bytes every time.

    Same bytes by default because the interesting cases are the two replays — one
    identical, one not — and each needs a baseline upload that is byte-for-byte
    what the replay will be compared against.
    """
    return capture_slots.upload_capture_slot(
        session,
        slot,
        stream=BytesIO(data),
        media_type="application/octet-stream",
    )


class TestUploadCaptureSlot:
    def test_persists_the_publication_provider_ref_before_an_active_switch(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        owner = build_user(db_session, "slot-provider-switch", superuser=True)
        _row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        slot = slots[0]
        backend = get_backend()
        switched = MagicMock(spec=StorageBackend)
        switched.backend_name = "s3"
        switched.provider_id = "s3"
        switched.transport = "s3"
        switched_ref = provider_ref_for_backend(switched, namespace="test")
        monkeypatch.setattr(
            staging_leases,
            "provider_ref_for_backend",
            lambda *_args, **_kwargs: switched_ref,
        )

        uploaded = _upload(db_session, slot)

        expected_ref = provider_ref_for_backend(
            backend, namespace=backend.namespace_for(uploaded.storage_key or "")
        )
        persisted_slot = json.loads(uploaded.receipt_json or "{}")
        lease = db_session.exec(
            select(StagingLease).where(
                (StagingLease.capture_upload_slot_id == uploaded.id)
                | (StagingLease.capture_upload_slot_origin_id == uploaded.id)
            )
        ).one()
        persisted_lease = json.loads(lease.receipt_json or "{}")
        assert persisted_slot["provider_ref"] == expected_ref
        assert persisted_lease["provider_ref"] == expected_ref

    def test_rejects_a_remote_legacy_receipt_without_a_provider_probe(
        self, db_session: Session
    ) -> None:
        owner = build_user(db_session, "slot-remote-legacy", superuser=True)
        _row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        slot = slots[0]
        lease = db_session.exec(
            select(StagingLease).where(StagingLease.capture_upload_slot_id == slot.id)
        ).one()
        legacy = {
            "key": slot.storage_key,
            "size": slot.size_bytes,
            "token": "legacy",
            "backend": "s3",
            "namespace": "bucket/prefix",
        }
        slot.receipt_json = json.dumps(legacy)
        lease.receipt_json = json.dumps(legacy)
        db_session.add(slot)
        db_session.add(lease)
        db_session.commit()
        backend = MagicMock(spec=StorageBackend)
        backend.backend_name = "s3"
        backend.provider_id = "s3"
        backend.transport = "s3"
        backend.namespace_for.return_value = "bucket/prefix"

        assert not staging_leases.reconcile_capture_slot(db_session, backend, slot)
        backend.creation_matches.assert_not_called()
        backend.adopt_existing.assert_not_called()
        backend.object_info.assert_not_called()

    def test_rejects_a_foreign_remote_receipt_without_a_provider_probe(
        self, db_session: Session
    ) -> None:
        owner = build_user(db_session, "slot-foreign-provider", superuser=True)
        _row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        slot = slots[0]
        lease = db_session.exec(
            select(StagingLease).where(StagingLease.capture_upload_slot_id == slot.id)
        ).one()
        receipt = {
            "key": slot.storage_key,
            "size": slot.size_bytes,
            "token": "foreign",
            "backend": "s3",
            "namespace": "bucket/prefix",
            "provider_ref": "foreign-provider",
        }
        slot.receipt_json = json.dumps(receipt)
        lease.receipt_json = json.dumps(receipt)
        db_session.add(slot)
        db_session.add(lease)
        db_session.commit()
        backend = MagicMock(spec=StorageBackend)
        backend.backend_name = "s3"
        backend.provider_id = "s3"
        backend.transport = "s3"
        backend.namespace_for.return_value = "bucket/prefix"

        assert not staging_leases.reconcile_capture_slot(db_session, backend, slot)
        backend.creation_matches.assert_not_called()
        backend.adopt_existing.assert_not_called()
        backend.object_info.assert_not_called()

    def test_a_slot_is_invisible_to_anyone_but_its_owner(
        self, db_session: Session
    ) -> None:
        owner = build_user(db_session, "slot-owner", superuser=True)
        other = build_user(db_session, "slot-other")
        _row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )

        # `not_found` rather than `forbidden`: the other user must not learn that
        # the slot exists, and they are a superuser here to prove the scope is by
        # ownership rather than by privilege.
        with pytest.raises(OperationError, match="not_found"):
            access.require_capture_slot(db_session, other, slots[0].id)

    def test_finalize_refuses_while_a_slot_is_still_empty(
        self, db_session: Session
    ) -> None:
        owner = build_user(db_session, "slot-owner", superuser=True)
        row, _slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )

        with pytest.raises(OperationError, match="incomplete"):
            capture_sessions.finalize_capture_upload(db_session, owner, row.id)

    def test_re_uploading_the_same_bytes_reuses_the_slot(
        self, db_session: Session
    ) -> None:
        # A browser retrying after a dropped connection. A second row here would
        # leave the first one's bytes owned by nothing.
        owner = build_user(db_session, "slot-owner", superuser=True)
        _row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        first = _upload(db_session, slots[0])

        replay = _upload(db_session, first)

        assert replay.id == first.id

    def test_re_uploading_different_bytes_is_refused(self, db_session: Session) -> None:
        owner = build_user(db_session, "slot-owner", superuser=True)
        _row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        uploaded = _upload(db_session, slots[0])

        with pytest.raises(ValueError, match="sha256"):
            _upload(db_session, uploaded, data=b"different!")

    def test_finalize_moves_the_item_to_review_once_every_slot_is_filled(
        self, db_session: Session
    ) -> None:
        owner = build_user(db_session, "slot-owner", superuser=True)
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        _upload(db_session, slots[0])

        finalized = capture_sessions.finalize_capture_upload(db_session, owner, row.id)

        assert finalized.state == InboxItemState.REVIEW

    def test_a_finalized_slot_accepts_no_further_upload(
        self, db_session: Session
    ) -> None:
        owner = build_user(db_session, "slot-owner", superuser=True)
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        uploaded = _upload(db_session, slots[0])
        capture_sessions.finalize_capture_upload(db_session, owner, row.id)

        with pytest.raises(ValueError, match="not_uploadable"):
            _upload(db_session, uploaded)

    @pytest.mark.anyio
    async def test_capture_slot_upload_cleans_temp_file_after_stream_disconnect(
        self, db_session: Session, db_factory, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
        incoming_dir = settings.incoming_dir
        incoming_dir.mkdir(parents=True)
        owner = build_user(db_session, "slot-disconnect", superuser=True)
        payload = _slot_payload(data=b"disconnect-me")
        _, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, payload
        )
        slot = slots[0]
        state = iter(
            [
                {
                    "type": "http.request",
                    "body": b"disconnect",
                    "more_body": True,
                },
                {"type": "http.disconnect"},
            ]
        )

        async def receive() -> dict[str, object]:
            return cast(dict[str, object], next(state))

        request = Request(
            {
                "type": "http",
                "http_version": "1.1",
                "method": "PUT",
                "scheme": "http",
                "path": f"/api/v1/inbox/capture-upload-slots/{slot.id}",
                "raw_path": b"/api/v1/inbox/capture-upload-slots",
                "query_string": b"",
                "headers": [
                    (b"content-length", str(len(b"disconnect-me")).encode()),
                    (b"content-type", b"application/octet-stream"),
                ],
                "server": ("testserver", 80),
                "client": ("testclient", 123),
            },
            receive,
        )

        with pytest.raises(ClientDisconnect):
            await inbox_api.put_capture_upload_slot(
                slot.id, request, actor=CommandActor.from_user(owner)
            )

        assert list(incoming_dir.iterdir()) == []

    def test_capture_source_mismatch_rejects_before_slot_write(
        self, db_session: Session
    ) -> None:
        owner = build_user(db_session, "slot-source", superuser=True)
        raw = _slot_payload().model_dump(mode="json")
        # Two different pages on the same provider: the request says it is uploading
        # for model 1234 while the captured source declares model 9999, so the bytes
        # would be attributed to a model the user never captured.
        #
        # `source_item_id` has to be absent for this guard to be the one that fires.
        # When an item id is present the canonical URL is bound to it, and a
        # mismatched page is rejected a step earlier by the canonicalizer — a
        # stronger check on a narrower input. This is the residual case: no item id,
        # so both URLs canonicalize cleanly and only comparing them catches it.
        raw["capture_source"]["source_item_id"] = None
        raw["capture_source"]["canonical_url"] = (
            "https://makerworld.com/en/models/9999-other"
        )
        with pytest.raises(importer.ImportError_, match="capture_source_url_mismatch"):
            capture_sessions.create_capture_upload_slots(
                db_session, owner, CaptureUploadSlotsCreate.model_validate(raw)
            )
        assert db_session.exec(select(InboxItem)).all() == []

    def test_capture_source_from_another_provider_rejects_before_slot_write(
        self,
        db_session: Session,
    ) -> None:
        owner = build_user(db_session, "slot-source-provider", superuser=True)
        raw = _slot_payload().model_dump(mode="json")
        raw["capture_source"]["canonical_url"] = "https://printables.com/model/1"

        # A URL that does not belong to the declared provider at all is refused when
        # the source is parsed: provider and URL are bound, so there is no canonical
        # form of a Printables URL under `makerworld`.
        with pytest.raises(importer.ImportError_, match="capture_source_url_mismatch"):
            capture_sessions.create_capture_upload_slots(
                db_session, owner, CaptureUploadSlotsCreate.model_validate(raw)
            )
        assert db_session.exec(select(InboxItem)).all() == []

    def test_capture_source_page_of_another_item_rejects_before_slot_write(
        self,
        db_session: Session,
    ) -> None:
        owner = build_user(db_session, "slot-source-item", superuser=True)
        raw = _slot_payload().model_dump(mode="json")
        raw["capture_source"]["canonical_url"] = (
            "https://makerworld.com/en/models/9999-other"
        )

        # Item id 1234 with model 9999's page: the canonical URL is bound to the
        # item, so this never reaches the URL comparison.
        with pytest.raises(importer.ImportError_, match="capture_source_url_mismatch"):
            capture_sessions.create_capture_upload_slots(
                db_session, owner, CaptureUploadSlotsCreate.model_validate(raw)
            )
        assert db_session.exec(select(InboxItem)).all() == []

    def test_a_replayed_capture_slot_reassigns_both_of_its_leases(
        self,
        db_session: Session,
    ) -> None:
        owner = build_user(db_session, "slot-restart", superuser=True)
        payload = _slot_payload()
        raw = payload.model_dump(mode="json")
        raw["files"].append(
            {
                "id": "second.stl",
                "filename": "second.stl",
                "media_type": "application/octet-stream",
                "size_bytes": 3,
                "sha256": hashlib.sha256(b"two").hexdigest(),
            }
        )
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, CaptureUploadSlotsCreate.model_validate(raw)
        )
        capture_slots.upload_capture_slot(
            db_session,
            slots[0],
            stream=BytesIO(b"slot-owned"),
            media_type="application/octet-stream",
        )
        capture_slots.upload_capture_slot(
            db_session,
            slots[1],
            stream=BytesIO(b"two"),
            media_type="application/octet-stream",
        )
        db_session.expire_all()  # simulates a new request/session identity map
        replay_slot = db_session.get(type(slots[0]), slots[0].id)
        assert replay_slot is not None
        assert (
            capture_slots.upload_capture_slot(
                db_session,
                replay_slot,
                stream=BytesIO(b"slot-owned"),
                media_type="application/octet-stream",
            ).id
            == slots[0].id
        )
        first = build_job(db_session, kind=JobKind.INGESTION_INBOX_IMPORT, owner=owner)
        second = build_job(db_session, kind=JobKind.INGESTION_INBOX_IMPORT, owner=owner)
        staging_leases.transfer_capture_slots_to_job(
            db_session, inbox_item_id=row.id, job_id=first.id
        )
        staging_leases.transfer_capture_slots_to_job(
            db_session, inbox_item_id=row.id, job_id=second.id
        )
        leases = db_session.exec(
            select(StagingLease).where(StagingLease.job_id == second.id)
        ).all()
        assert len(leases) == 2
        assert {lease.capture_upload_slot_origin_id for lease in leases} == {
            slot.id for slot in slots
        }

    def test_capture_slot_restart_reconciles_published_object_without_receipt(
        self,
        db_session: Session,
    ) -> None:
        owner = build_user(db_session, "slot-crash-restart", superuser=True)
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        slot = slots[0]
        backend = get_backend()
        assert slot.storage_key is not None

        # Simulate create-only success followed by process death before slot and
        # lease receipt persistence.
        backend.create_bytes(b"slot-owned", slot.storage_key)
        db_session.expire_all()
        recovered_slot = db_session.get(CaptureUploadSlot, slot.id)
        assert recovered_slot is not None
        assert recovered_slot.receipt_json is None
        assert staging_leases.reconcile_capture_slot(
            db_session, backend, recovered_slot
        )
        db_session.commit()

        assert recovered_slot.state == CaptureUploadSlotState.UPLOADED
        assert recovered_slot.receipt_json is not None
        disposal.dismiss(db_session, row)
        assert backend.exists(slot.storage_key)
        process_storage_delete_intents()
        assert not backend.exists(slot.storage_key)

    def test_capture_cover_attaches_before_raw_slot_receipt_is_released(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from PIL import Image

        owner = build_user(db_session, "slot-cover", superuser=True)
        image = io.BytesIO()
        Image.new("RGB", (8, 8), "navy").save(image, format="PNG")
        cover_bytes = image.getvalue()
        raw = _slot_payload().model_dump(mode="json")
        raw["cover"] = {
            "id": "cover",
            "filename": "cover.png",
            "media_type": "image/png",
            "size_bytes": len(cover_bytes),
            "sha256": hashlib.sha256(cover_bytes).hexdigest(),
        }
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, CaptureUploadSlotsCreate.model_validate(raw)
        )
        file_slot, cover_slot = slots
        capture_slots.upload_capture_slot(
            db_session,
            file_slot,
            stream=BytesIO(b"slot-owned"),
            media_type="application/octet-stream",
        )
        capture_slots.upload_capture_slot(
            db_session, cover_slot, stream=BytesIO(cover_bytes), media_type="image/png"
        )
        model = build_model(
            db_session,
            name="Cover import",
            slug=f"cover-import-{uuid.uuid4().hex}",
            hash=uuid.uuid4().hex * 2,
        )
        source = ModelProvenanceSource(
            model_id=model.id,
            provider="makerworld",
            # All three of provider, item id and canonical URL have to match the
            # captured manifest: the cover is attached to *exactly one* provenance
            # source, and an attach that matched zero or two would silently skip
            # publication instead of raising.
            source_item_id="1234",
            canonical_url="https://makerworld.com/en/models/1234-widget",
            identity_key=uuid.uuid4().hex * 2,
        )
        db_session.add(source)
        row.resulting_model_id = model.id
        db_session.add(row)
        db_session.commit()
        monkeypatch.setattr(
            source_covers,
            "prepare_candidate",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                RuntimeError("cover publish failed")
            ),
        )
        with pytest.raises(RuntimeError, match="cover publish failed"):
            completion._attach_capture_cover(db_session, row)
        assert db_session.get(type(cover_slot), cover_slot.id) is not None
        attached: list[int] = []
        monkeypatch.setattr(
            source_covers,
            "prepare_candidate",
            lambda _s, _b, **kwargs: attached.append(kwargs["provenance_source_id"]),
        )
        assert completion._attach_capture_cover(db_session, row)
        assert attached == [source.id]
        assert capture_slots.cleanup_capture_slots(db_session, row)
        db_session.commit()
        assert db_session.get(type(cover_slot), cover_slot.id) is None

    @pytest.mark.parametrize("failure", ["invalid_image", "postprocess"])
    def test_capture_cover_service_temp_is_cleaned_when_processing_fails(
        self,
        db_session: Session,
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
        failure: str,
    ) -> None:
        """Service staging is distinct from the API request temp and is always cleaned."""
        from PIL import Image

        monkeypatch.setitem(_overlay, "staging_dir", tmp_path)
        incoming_dir = settings.incoming_dir
        incoming_dir.mkdir(parents=True)
        if failure == "invalid_image":
            cover_bytes = b"not-an-image"
        else:
            image = io.BytesIO()
            Image.new("RGB", (8, 8), "navy").save(image, format="PNG")
            cover_bytes = image.getvalue()

            def fail_postprocess(*_args: object, **_kwargs: object) -> object:
                raise RuntimeError("injected cover postprocess failure")

            monkeypatch.setattr(
                capture_slots, "process_source_cover_upload", fail_postprocess
            )

        raw = _slot_payload().model_dump(mode="json")
        raw["cover"] = {
            "id": "cover",
            "filename": "cover.png",
            "media_type": "image/png",
            "size_bytes": len(cover_bytes),
            "sha256": hashlib.sha256(cover_bytes).hexdigest(),
        }
        owner = build_user(db_session, f"cover-service-{failure}", superuser=True)
        _, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, CaptureUploadSlotsCreate.model_validate(raw)
        )
        cover_slot = next(slot for slot in slots if slot.role == "cover")

        expected_error = ValueError if failure == "invalid_image" else RuntimeError
        with pytest.raises(expected_error):
            capture_slots.upload_capture_slot(
                db_session,
                cover_slot,
                stream=BytesIO(cover_bytes),
                media_type="image/png",
            )

        assert list(incoming_dir.iterdir()) == []
        db_session.expire_all()
        fresh_slot = db_session.get(CaptureUploadSlot, cover_slot.id)
        assert fresh_slot is not None
        assert fresh_slot.state == CaptureUploadSlotState.PENDING
        assert (
            db_session.exec(
                select(StagingLease).where(
                    StagingLease.capture_upload_slot_id == cover_slot.id
                )
            ).one()
            is not None
        )


class TestCaptureSlotStagingCleanup:
    """Spool cleanup is best effort: a failure is logged, never raised over the outcome."""

    @staticmethod
    def _fail_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
        def fail(*_args: object, **_kwargs: object) -> bool:
            raise OSError("staging volume unavailable")

        monkeypatch.setattr(staging_leases, "remove_capture_slot_staging", fail)

    def test_logs_a_failed_cleanup_without_masking_the_upload_error(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch, caplog
    ) -> None:
        owner = build_user(db_session, "cleanup-log-owner", superuser=True)
        _, (slot,) = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        self._fail_cleanup(monkeypatch)

        with (
            caplog.at_level("WARNING", logger="app.modules.ingestion.inbox"),
            pytest.raises(ValueError, match="capture_upload_sha256_mismatch"),
        ):
            # Same size, different bytes: the upload itself fails.
            _upload(db_session, slot, b"slot-ownez")

        assert f"capture slot staging cleanup failed slot_id={slot.id}" in caplog.text

    def test_route_cleanup_logs_a_failure_instead_of_raising(
        self, monkeypatch: pytest.MonkeyPatch, caplog
    ) -> None:
        self._fail_cleanup(monkeypatch)

        with caplog.at_level("WARNING", logger="app.api.v1.inbox"):
            inbox_api._cleanup_capture_slot_staging("slot-cleanup-log")

        assert (
            "capture slot staging cleanup failed slot_id=slot-cleanup-log"
            in caplog.text
        )


class TestCleanupCaptureSlots:
    def test_capture_slot_cleanup_later_failure_preserves_all_slot_ownership(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Cleanup is all-or-nothing when a later durable intent cannot be made."""
        raw = _slot_payload().model_dump(mode="json")
        raw["files"].append(
            {
                "id": "second.stl",
                "filename": "second.stl",
                "media_type": "application/octet-stream",
                "size_bytes": 3,
                "sha256": hashlib.sha256(b"two").hexdigest(),
            }
        )
        owner = build_user(db_session, "slot-cleanup-atomic", superuser=True)
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, CaptureUploadSlotsCreate.model_validate(raw)
        )
        capture_slots.upload_capture_slot(
            db_session,
            slots[0],
            stream=BytesIO(b"slot-owned"),
            media_type="application/octet-stream",
        )
        capture_slots.upload_capture_slot(
            db_session,
            slots[1],
            stream=BytesIO(b"two"),
            media_type="application/octet-stream",
        )
        original_enqueue = enqueue_prevalidated_receipt
        calls = 0

        def fail_second(*args: object, **kwargs: object) -> object:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("intent store unavailable")
            return original_enqueue(*args, **kwargs)

        monkeypatch.setattr(capture_slots, "enqueue_prevalidated_receipt", fail_second)

        assert not capture_slots.cleanup_capture_slots(db_session, row)
        db_session.commit()
        db_session.expire_all()

        assert {
            slot.id for slot in db_session.exec(select(CaptureUploadSlot)).all()
        } >= {slot.id for slot in slots}
        assert len(db_session.exec(select(StagingLease)).all()) == 2
        assert db_session.exec(select(StorageDeleteIntent)).all() == []

    def test_the_delete_intent_processor_retries_rather_than_losing_bytes(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.db.models import StorageDeleteIntent
        from app.modules.storage import storage_deletion

        owner = build_user(db_session, "slot-retry-owner", superuser=True)
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        slot = capture_slots.upload_capture_slot(
            db_session,
            slots[0],
            stream=BytesIO(b"slot-owned"),
            media_type="application/octet-stream",
        )
        assert slot.storage_key is not None
        assert capture_slots.cleanup_capture_slots(db_session, row)
        db_session.commit()
        backend = get_backend()
        monkeypatch.setattr(
            backend,
            "rollback_create",
            lambda _receipt: (_ for _ in ()).throw(OSError("offline")),
        )
        result = storage_deletion.process_storage_delete_intents()
        assert result.pending == 1
        intent = db_session.exec(select(StorageDeleteIntent)).one()
        assert intent.status == "retry"
        assert backend.exists(slot.storage_key)

        # A receiver must fail closed when deletion cannot prove this is our object.
        monkeypatch.setattr(backend, "rollback_create", lambda _receipt: False)
        intent.next_attempt_at = utcnow() - timedelta(seconds=1)
        db_session.commit()
        result = storage_deletion.process_storage_delete_intents()
        assert result.blocked == 1
        db_session.expire_all()
        blocked_intent = db_session.get(StorageDeleteIntent, intent.id)
        assert blocked_intent is not None
        assert blocked_intent.status == "blocked"
        assert backend.exists(slot.storage_key)

    def test_capture_slot_cleanup_enqueues_before_post_commit_delete(
        self,
        db_session: Session,
    ) -> None:
        """Slot bytes remain until the committed outbox processor consumes receipt."""
        from app.db.models import StorageDeleteIntent
        from app.modules.storage.storage_deletion import process_storage_delete_intents

        owner = build_user(db_session, "slot-outbox-owner", superuser=True)
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        slot = capture_slots.upload_capture_slot(
            db_session,
            slots[0],
            stream=BytesIO(b"slot-owned"),
            media_type="application/octet-stream",
        )
        assert slot.storage_key is not None
        backend = get_backend()
        assert backend.exists(slot.storage_key)

        assert capture_slots.cleanup_capture_slots(db_session, row)
        assert backend.exists(slot.storage_key)
        assert (
            db_session.exec(select(StorageDeleteIntent)).one().key == slot.storage_key
        )
        db_session.commit()
        assert backend.exists(slot.storage_key)

        assert process_storage_delete_intents().completed == 1
        assert not backend.exists(slot.storage_key)

    @pytest.mark.parametrize("created", [True, False])
    def test_finished_capture_retires_only_the_candidate_when_commit_fails(
        self,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
        created: bool,
        make_model,
        make_provenance_source,
    ) -> None:
        from PIL import Image

        image = io.BytesIO()
        Image.new("RGB", (8, 8), "navy").save(image, format="PNG")
        image_bytes = image.getvalue()
        from app.db.models import (
            JobKind,
            JobState,
            OwnedStorageObject,
            StorageDeleteIntent,
            StorageObjectState,
        )
        from app.modules.storage.storage_backend.runtime import get_backend
        from app.modules.work.contracts import JobExecution
        from tests.factories.ops import build_job

        owner = build_user(
            db_session, f"cover-commit-failure-{created}", superuser=True
        )
        model = make_model()
        source = make_provenance_source(model)
        backend = get_backend()
        original_key = original_bytes = None
        db_session.commit()
        if not created:
            original = source_covers.put(
                db_session,
                backend,
                provenance_source_id=source.id,
                actor_id=owner.id,
                data=image_bytes,
                content_type="image/png",
            )
            db_session.commit()
            original_key = original.cover.storage_key
            original_bytes = backend.read_bytes(original_key)
        row = InboxItem(
            owner_user_id=owner.id,
            source_kind="browser",
            source_url="https://makerworld.com/en/models/1234-widget",
            state=InboxItemState.IMPORTING,
        )
        db_session.add(row)
        db_session.commit()
        stored_job = build_job(
            db_session, kind=JobKind.INGESTION_INBOX_IMPORT, state=JobState.COMPLETED
        )
        row.job_id = stored_job.id
        db_session.add(row)
        db_session.commit()
        execution = JobExecution(
            stored_job.id, stored_job.attempts, stored_job.execution_epoch
        )
        candidate = source_covers.prepare_candidate(
            db_session,
            backend,
            provenance_source_id=source.id,
            actor_id=owner.id,
            data=image_bytes,
            content_type="image/png",
        )

        class _Factory:
            def scoped_session(self):
                class _Scope:
                    def __enter__(self):
                        return db_session

                    def __exit__(self, *args):
                        return None

                return _Scope()

        job = type(
            "Job",
            (),
            {"state": "completed", "model_id": model.id, "result": None, "failed": 0},
        )()
        monkeypatch.setattr(registry, "get", lambda _job_id: job)
        monkeypatch.setattr(
            completion, "record_v2_results", lambda *_args: (True, 1, 0)
        )
        monkeypatch.setattr(
            completion, "_attach_capture_cover", lambda *_args: candidate
        )
        monkeypatch.setattr(
            capture_slots, "cleanup_capture_slots", lambda *_args, **_kwargs: True
        )
        with monkeypatch.context() as failure:
            failure.setattr(
                db_session,
                "commit",
                lambda: (_ for _ in ()).throw(RuntimeError("commit failed")),
            )
            with pytest.raises(RuntimeError, match="commit failed"):
                completion.finish_import(row.id, execution, _Factory())
        db_session.expire_all()
        visible = source_covers.get(db_session, source.id)
        assert (visible.storage_key if visible else None) == original_key
        if original_key is not None:
            assert backend.read_bytes(original_key) == original_bytes
        proof = db_session.get(OwnedStorageObject, candidate.publication.reservation.id)
        assert proof.state is StorageObjectState.RETIRING
        intents = db_session.exec(select(StorageDeleteIntent)).all()
        assert [intent.key for intent in intents] == [candidate.publication.receipt.key]
        assert db_session.get(InboxItem, row.id).state is InboxItemState.IMPORTING

    def test_a_rolled_back_slot_cleanup_leaves_everything_in_place(
        self,
        db_session: Session,
    ) -> None:
        from app.db.models import StorageDeleteIntent

        owner = build_user(db_session, "slot-rollback-owner", superuser=True)
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        slot = capture_slots.upload_capture_slot(
            db_session,
            slots[0],
            stream=BytesIO(b"slot-owned"),
            media_type="application/octet-stream",
        )
        assert slot.storage_key is not None
        slot_id = slot.id
        slot_key = slot.storage_key
        assert capture_slots.cleanup_capture_slots(db_session, row)
        db_session.rollback()
        db_session.expire_all()

        assert db_session.get(CaptureUploadSlot, slot_id) is not None
        assert db_session.exec(
            select(StagingLease).where(StagingLease.capture_upload_slot_id == slot_id)
        ).one()
        assert get_backend().exists(slot_key)
        assert db_session.exec(select(StorageDeleteIntent)).all() == []


def _make_item(db_session: Session, owner: User, **overrides) -> InboxItem:
    defaults = dict(
        owner_user_id=owner.id,
        source_url="https://example.com/model",
        source_hostname="example.com",
        state=InboxItemState.CAPTURED,
    )
    defaults.update(overrides)
    row = InboxItem(**defaults)
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


class TestImportItem:
    @pytest.mark.anyio
    @pytest.mark.parametrize("requested", [["missing"], ["ok", "missing"]])
    async def test_import_route_rejects_invalid_v2_selection_before_scheduling(
        self, db_session: Session, db_factory, requested: list[str]
    ) -> None:
        owner = build_user(
            db_session, f"import-selection-route-{len(requested)}", superuser=True
        )
        row = _make_item(
            db_session,
            owner,
            source_url="https://makerworld.com/en/models/1234-widget",
            source_hostname="makerworld.com",
            state=InboxItemState.REVIEW,
            manifest_json=json.dumps(
                {
                    "schema_version": 2,
                    "kind": "model_files",
                    "source": _capture_source(),
                    "files": [
                        {"id": "ok", "name": "ok.stl", "file_type": "stl", "size": 1}
                    ],
                    "selected_ids": ["ok"],
                }
            ),
        )
        assert row.id is not None
        jobs_before = db_session.exec(select(Job)).all()

        with pytest.raises(OperationError) as exc_info:
            await inbox_api.import_item(
                row.id,
                InboxImportRequest(selected_ids=requested),
                actor=CommandActor.from_user(owner),
            )

        assert exc_info.value.kind is ErrorKind.UNPROCESSABLE
        assert exc_info.value.detail == "file_selection_invalid"
        assert db_session.exec(select(Job)).all() == jobs_before


class TestRetry:
    def test_retry_returns_transferred_capture_slot_leases_to_review(
        self,
        db_session: Session,
    ) -> None:
        """A failed durable capture can be retried after its import job owned slots."""
        owner = build_user(db_session, "slot-retry-after-transfer", superuser=True)
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        capture_slots.upload_capture_slot(
            db_session,
            slots[0],
            stream=BytesIO(b"slot-owned"),
            media_type="application/octet-stream",
        )
        row.state = InboxItemState.FAILED
        row.retryable = True
        job = build_job(db_session, kind=JobKind.INGESTION_INBOX_IMPORT, owner=owner)
        row.job_id = job.id
        staging_leases.transfer_capture_slots_to_job(
            db_session, inbox_item_id=row.id, job_id=job.id
        )
        db_session.commit()

        retried = review.retry(db_session, row)

        assert retried.state == InboxItemState.REVIEW
        lease = db_session.exec(
            select(StagingLease).where(
                StagingLease.capture_upload_slot_id == slots[0].id
            )
        ).one()
        assert lease.job_id is None
        assert lease.capture_upload_slot_origin_id is None

    def test_retry_partial_queues_an_import_of_the_failed_selection_only(
        self, client: TestClient, db_session: Session
    ) -> None:
        owner = build_user(db_session, "retry-partial-api", superuser=True)
        row = _make_item(
            db_session,
            owner,
            state=InboxItemState.COMPLETED,
            completion="partial",
            retryable=True,
            manifest_json='{"kind":"model_files","selected_ids":["bad"]}',
        )
        result = InboxItemResult(
            inbox_item_id=row.id,
            source_selection_id="bad",
            result_key="self",
            original_filename="bad.stl",
            state=InboxItemResultState.FAILED,
            error_code="captured_artifact_trashed",
            retryable=True,
        )
        db_session.add(result)
        db_session.commit()
        headers = {
            "Authorization": f"Bearer {create_access_token(owner.id, owner.username, scope='write')}"
        }

        response = client.post(f"/api/v1/inbox/{row.id}/retry", headers=headers)

        assert response.status_code == 200, response.text
        db_session.expire_all()
        retried = db_session.get(InboxItem, row.id)
        assert retried is not None and retried.job_id is not None
        status = jobs.get(retried.job_id)
        assert (
            status.state if status else None,
            stored_data.selected_ids(retried.manifest_json),
        ) == (
            "queued",
            ["bad"],
        )

    @pytest.mark.anyio
    async def test_retry_route_rejects_invalid_v2_selection_before_scheduling(
        self,
        db_session: Session,
        db_factory,
    ) -> None:
        owner = build_user(db_session, "retry-selection-route", superuser=True)
        row = _make_item(
            db_session,
            owner,
            source_url="https://makerworld.com/en/models/1234-widget",
            source_hostname="makerworld.com",
            state=InboxItemState.FAILED,
            retryable=True,
            manifest_json=json.dumps(
                {
                    "schema_version": 2,
                    "kind": "model_files",
                    "source": _capture_source(),
                    "files": [
                        {"id": "ok", "name": "ok.stl", "file_type": "stl", "size": 1}
                    ],
                    "selected_ids": ["missing"],
                }
            ),
        )
        assert row.id is not None
        jobs_before = db_session.exec(select(Job)).all()

        with pytest.raises(OperationError) as exc_info:
            await inbox_api.retry_item(row.id, actor=CommandActor.from_user(owner))

        assert exc_info.value.kind is ErrorKind.UNPROCESSABLE
        assert exc_info.value.detail == "file_selection_invalid"
        assert db_session.exec(select(Job)).all() == jobs_before

    def test_retry_item_resolves_again_when_returned_to_captured(
        self,
        client: TestClient,
        db_session: Session,
        monkeypatch,
        work_engine: InlineJobEngine,
    ) -> None:
        headers = _headers(db_session, "retry-success", admin=True)
        owner = build_user(db_session, "retry-success-owner", superuser=True)
        row = _make_item(
            db_session,
            owner,
            state=InboxItemState.FAILED,
            retryable=True,
            manifest_json="",
        )
        calls: list[int] = []

        async def fake_resolve(item_id: int, **kwargs) -> None:
            # A resolve always moves the item on from CAPTURED, as the real one
            # does; otherwise the resolve source would find it pending again.
            calls.append(item_id)
            with get_session_factory().scoped_session() as session:
                item = session.get(InboxItem, item_id)
                assert item is not None
                item.state = InboxItemState.REVIEW
                session.add(item)
                session.commit()

        monkeypatch.setattr(resolution, "resolve", fake_resolve)

        response = client.post(f"/api/v1/inbox/{row.id}/retry", headers=headers)
        work_engine.drain()

        assert response.json()["state"] == "captured"
        assert calls == [row.id]


class TestDismiss:
    def test_capture_slot_lease_uses_slot_owner_for_dismiss(
        self, db_session: Session
    ) -> None:
        """Dismiss finds the lease through the same capture-slot identity that created it."""
        owner = build_user(db_session, "slot-dismiss-owner", superuser=True)
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )

        disposal.dismiss(db_session, row)

        dismissed = db_session.get(InboxItem, row.id)
        assert dismissed is not None
        assert dismissed.state == InboxItemState.DISMISSED
        assert (
            db_session.exec(
                select(StagingLease).where(
                    StagingLease.capture_upload_slot_id == slots[0].id
                )
            ).all()
            == []
        )

    def test_dismiss_durably_releases_uploaded_capture_slot_bytes(
        self,
        db_session: Session,
    ) -> None:
        owner = build_user(db_session, "slot-dismiss-uploaded", superuser=True)
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        slot = capture_slots.upload_capture_slot(
            db_session,
            slots[0],
            stream=BytesIO(b"slot-owned"),
            media_type="application/octet-stream",
        )
        assert slot.storage_key is not None

        disposal.dismiss(db_session, row)

        assert db_session.get(CaptureUploadSlot, slot.id) is None
        assert (
            db_session.exec(
                select(StagingLease).where(
                    StagingLease.capture_upload_slot_id == slot.id
                )
            ).all()
            == []
        )
        intent = db_session.exec(select(StorageDeleteIntent)).one()
        assert (intent.resource_kind, intent.resource_id, intent.key) == (
            "capture_upload_slot",
            slot.id,
            slot.storage_key,
        )

    def test_dismiss_keeps_capture_slot_when_delete_intent_cannot_be_enqueued(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        owner = build_user(db_session, "slot-dismiss-retry", superuser=True)
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        slot = capture_slots.upload_capture_slot(
            db_session,
            slots[0],
            stream=BytesIO(b"slot-owned"),
            media_type="application/octet-stream",
        )
        monkeypatch.setattr(
            capture_slots,
            "enqueue_prevalidated_receipt",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                OSError("intent unavailable")
            ),
        )

        with pytest.raises(OperationError, match="staging_cleanup_failed"):
            disposal.dismiss(db_session, row)
        db_session.commit()
        db_session.expire_all()

        retained = db_session.get(InboxItem, row.id)
        assert retained is not None
        assert retained.state == InboxItemState.CAPTURED
        assert db_session.get(CaptureUploadSlot, slot.id) is not None
        assert db_session.exec(
            select(StagingLease).where(StagingLease.capture_upload_slot_id == slot.id)
        ).one()

    def test_capture_slot_dismiss_preserves_unadoptable_collision(
        self,
        db_session: Session,
    ) -> None:
        owner = build_user(db_session, "slot-collision-preserved", superuser=True)
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        slot = slots[0]
        assert slot.storage_key is not None
        backend = get_backend()
        backend.create_bytes(b"foreign-bytes", slot.storage_key)

        with pytest.raises(OperationError, match="staging_cleanup_failed"):
            disposal.dismiss(db_session, row)
        assert backend.read_bytes(slot.storage_key) == b"foreign-bytes"
        assert db_session.get(CaptureUploadSlot, slot.id) is not None

    def test_dismiss_keeps_the_uploaded_files_of_another_capture(
        self, db_session: Session
    ) -> None:
        dismissed, _ = capture_sessions.create_capture_upload_slots(
            db_session,
            build_user(db_session, "slot-dismiss-one", superuser=True),
            _slot_payload(),
        )
        _, kept = capture_sessions.create_capture_upload_slots(
            db_session,
            build_user(db_session, "slot-dismiss-other", superuser=True),
            _slot_payload(),
        )
        kept_id = _upload(db_session, kept[0]).id

        disposal.dismiss(db_session, dismissed)

        db_session.expire_all()
        assert db_session.get(CaptureUploadSlot, kept_id) is not None
        assert db_session.exec(select(StorageDeleteIntent)).all() == []


class TestPruneExpiredBrowserLeases:
    def test_expired_uploaded_capture_slot_fails_inbox_after_durable_cleanup(
        self,
        db_session: Session,
    ) -> None:
        owner = build_user(db_session, "slot-expiry-owner", superuser=True)
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        slot = capture_slots.upload_capture_slot(
            db_session,
            slots[0],
            stream=BytesIO(b"slot-owned"),
            media_type="application/octet-stream",
        )
        lease = db_session.exec(
            select(StagingLease).where(StagingLease.capture_upload_slot_id == slot.id)
        ).one()
        lease.expires_at = utcnow() - timedelta(seconds=1)
        db_session.commit()

        assert disposal.prune_expired_browser_leases() == 1
        db_session.expire_all()
        expired_item = db_session.get(InboxItem, row.id)
        assert expired_item is not None
        assert expired_item.state == InboxItemState.FAILED
        assert expired_item.error_code == "staging_expired"


class TestTerminalCaptureCleanup:
    def test_terminal_cleanup_attaches_durable_receipt_without_provider_or_spool_io(
        self, db_session, monkeypatch
    ):
        owner = build_user(db_session, "terminal-receipt-owner", superuser=True)
        item, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        slot = _upload(db_session, slots[0])
        key = slot.storage_key
        backend = get_backend()

        def forbidden(*args, **kwargs):
            raise AssertionError("terminal cleanup performed external I/O")

        monkeypatch.setattr(backend, "creation_matches", forbidden)
        monkeypatch.setattr(backend, "object_info", forbidden)
        monkeypatch.setattr(staging_leases, "remove_capture_slot_staging", forbidden)
        assert capture_slots.cleanup_capture_slots(db_session, item, durable_only=True)
        db_session.commit()
        assert db_session.exec(select(CaptureUploadSlot)).all() == []
        assert db_session.exec(select(StagingLease)).all() == []
        intent = db_session.exec(select(StorageDeleteIntent)).one()
        assert intent.key == key
        assert intent.status == "pending"
        assert backend.read_bytes(key) == b"slot-owned"

    @pytest.mark.parametrize("incomplete", ["spool", "receipt"])
    def test_terminal_cleanup_defers_incomplete_publication_without_losing_staging_owner(
        self, db_session, monkeypatch, incomplete
    ):
        owner = build_user(
            db_session, f"terminal-deferred-{incomplete}", superuser=True
        )
        item, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        slot = slots[0]
        if incomplete == "spool":
            path = staging_leases.prepare_capture_slot_staging(
                db_session, slot_id=slot.id
            )
            with staging_leases.open_capture_slot_staging(
                db_session, slot_id=slot.id
            ) as output:
                output.write(b"part")
            db_session.commit()
        else:
            slot = _upload(db_session, slot)
            slot.receipt_json = None
            db_session.add(slot)
            db_session.commit()
        lease = db_session.exec(
            select(StagingLease).where(StagingLease.capture_upload_slot_id == slot.id)
        ).one()
        lease_id = lease.id
        backend = get_backend()

        def forbidden(*args, **kwargs):
            raise AssertionError("deferred cleanup performed external I/O")

        monkeypatch.setattr(backend, "object_info", forbidden)
        monkeypatch.setattr(backend, "creation_matches", forbidden)
        monkeypatch.setattr(staging_leases, "remove_capture_slot_staging", forbidden)
        assert not capture_slots.cleanup_capture_slots(
            db_session, item, durable_only=True
        )
        db_session.commit()
        assert db_session.get(CaptureUploadSlot, slot.id) is not None
        assert db_session.get(StagingLease, lease_id) is not None
        assert db_session.exec(select(StorageDeleteIntent)).all() == []
        if incomplete == "spool":
            assert path.read_bytes() == b"part"
        else:
            assert backend.read_bytes(slot.storage_key) == b"slot-owned"


class TestPublishedSlotInputCustody:
    @pytest.mark.parametrize("materialization", ["local", "stream"])
    def test_cancelled_import_retains_published_slot_during_active_read(
        self,
        db_session,
        make_user,
        local_storage,
        monkeypatch,
        materialization,
    ):
        from concurrent.futures import ThreadPoolExecutor
        from contextlib import closing
        from threading import Event

        from app.db.session import override_session_factory
        from app.modules.storage.storage_backend.runtime import get_backend
        from app.modules.work import runner, service
        from tests.factories.content import three_mf
        from tests.factories.ops import build_job_context

        owner = make_user(superuser=True)
        body = three_mf()
        item, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload(body)
        )
        slot = _upload(db_session, slots[0], body)
        assert slot.storage_key is not None
        slot_id, item_id, key = slot.id, item.id, slot.storage_key
        capture_sessions.finalize_capture_upload(db_session, owner, item_id)
        db_session.expire_all()
        item = db_session.get(InboxItem, item_id)
        assert item is not None
        job_id = review.begin_import(db_session, item, ["widget.3mf"])
        assert job_id is not None
        lease_id = db_session.exec(
            select(StagingLease.id).where(
                StagingLease.capture_upload_slot_origin_id == slot_id
            )
        ).one()
        context = build_job_context(job_id)
        definition = {
            definition.name: definition for definition in inbox_jobs.definitions()
        }[JobKind.INGESTION_INBOX_IMPORT]
        factory = get_session_factory()
        backend = get_backend()
        entered, resume = Event(), Event()
        copy = batch_import._copy_import_source

        def pause_source(source, target, **kwargs):
            with source.open("rb") as opened:
                assert opened.read(1) == body[:1]
                entered.set()
                assert resume.wait(timeout=10), (
                    "parent did not resume published slot reader"
                )
                return copy(source, target, **kwargs)

        def actor():
            override_session_factory(factory)
            return runner._run_step(
                definition.steps[0], context, mutating=definition.mutating
            )

        def attempt_dismiss(row):
            try:
                disposal.dismiss(db_session, row)
            except OperationError as exc:
                db_session.rollback()
                return exc.code
            return "dismissed"

        if materialization == "local":
            monkeypatch.setattr(batch_import, "_copy_import_source", pause_source)
        else:
            stream = backend.stream_chunks

            def pause_stream(key, *args, **kwargs):
                with closing(stream(key, *args, **kwargs)) as chunks:
                    first = next(chunks)
                    yield first
                    entered.set()
                    assert resume.wait(timeout=10), (
                        "parent did not resume slot materialization"
                    )
                    yield from chunks

            monkeypatch.setattr(backend, "direct_path", lambda key: None)
            monkeypatch.setattr(backend, "stream_chunks", pause_stream)
        _ = owner.id, owner.is_superuser
        db_session.expunge(owner)

        with ThreadPoolExecutor(max_workers=1) as executor:
            running = executor.submit(actor)
            try:
                assert entered.wait(timeout=10), "published slot reader never started"
                service.cancel(job_id, actor=owner)
                db_session.expire_all()
                cancelled = db_session.get(InboxItem, item_id)
                assert (
                    cancelled is not None and cancelled.state == InboxItemState.FAILED
                )
                outcome = attempt_dismiss(cancelled)
                process_storage_delete_intents()

                assert not running.done()
                assert backend.read_bytes(key) == body
                assert outcome == "staging_cleanup_failed"
                with factory.scoped_session() as session:
                    assert session.get(CaptureUploadSlot, slot_id) is not None
                    assert session.get(StagingLease, lease_id) is not None
                    assert (
                        session.exec(
                            select(StorageDeleteIntent).where(
                                StorageDeleteIntent.key == key
                            )
                        ).all()
                        == []
                    )
            finally:
                resume.set()
                running.result(timeout=15)

        db_session.expire_all()
        terminal = db_session.get(InboxItem, item_id)
        assert terminal is not None
        disposal.dismiss(db_session, terminal)
        process_storage_delete_intents()
        assert not backend.exists(key)
        with factory.scoped_session() as session:
            assert session.get(CaptureUploadSlot, slot_id) is None
            assert session.get(StagingLease, lease_id) is None

    def test_cancel_before_window_claim_never_opens_published_source(
        self,
        db_session,
        make_user,
        local_storage,
        monkeypatch,
    ):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        from app.db.session import override_session_factory
        from app.modules.storage.storage_backend.runtime import get_backend
        from app.modules.work import runner, service
        from tests.factories.content import three_mf
        from tests.factories.ops import build_job_context

        owner = make_user(superuser=True)
        body = three_mf()
        item, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload(body)
        )
        slot = _upload(db_session, slots[0], body)
        assert slot.storage_key is not None
        slot_id, item_id, key = slot.id, item.id, slot.storage_key
        capture_sessions.finalize_capture_upload(db_session, owner, item_id)
        db_session.expire_all()
        item = db_session.get(InboxItem, item_id)
        assert item is not None
        job_id = review.begin_import(db_session, item, ["widget.3mf"])
        assert job_id is not None
        lease_id = db_session.exec(
            select(StagingLease.id).where(
                StagingLease.capture_upload_slot_origin_id == slot_id
            )
        ).one()
        context = build_job_context(job_id)
        definition = {
            definition.name: definition for definition in inbox_jobs.definitions()
        }[JobKind.INGESTION_INBOX_IMPORT]
        factory = get_session_factory()
        backend = get_backend()

        from app.db.models import CapacityReservation, IngestionScratchWindow
        from app.modules.ingestion import scratch_windows

        entered, resume = Event(), Event()
        reads = []

        def forbidden_read(key):
            reads.append(key)
            raise AssertionError("cancelled claimant opened its published source")

        def actor():
            override_session_factory(factory)
            return runner._run_step(
                definition.steps[0], context, mutating=definition.mutating
            )

        # Pause before entering the authority transaction, so cancellation can
        # win without waiting for the claimant's SQLite writer lock.
        create = scratch_windows.create_window

        def pause_prepared(*args, **kwargs):
            window = create(*args, **kwargs)
            entered.set()
            assert resume.wait(timeout=10), "parent did not resume prepared window"
            return window

        monkeypatch.setattr(scratch_windows, "create_window", pause_prepared)
        monkeypatch.setattr(backend, "direct_path", forbidden_read)
        _ = owner.id, owner.is_superuser
        db_session.expunge(owner)
        with ThreadPoolExecutor(max_workers=1) as executor:
            running = executor.submit(actor)
            try:
                assert entered.wait(timeout=10), "window was not prepared"
                service.cancel(job_id, actor=owner)
                db_session.expire_all()
                terminal = db_session.get(InboxItem, item_id)
                assert terminal is not None
                disposal.dismiss(db_session, terminal)
                process_storage_delete_intents()
                assert not backend.exists(key)
            finally:
                resume.set()
                running.result(timeout=15)
        assert reads == []
        with factory.scoped_session() as session:
            assert session.get(CaptureUploadSlot, slot_id) is None
            assert session.get(StagingLease, lease_id) is None
            assert session.exec(select(IngestionScratchWindow)).all() == []
            assert session.exec(select(CapacityReservation)).all() == []


class TestCaptureRecovery:
    def test_replayed_request_keeps_uploaded_slots(self, db_session, make_user):
        owner = make_user(superuser=True)
        payload = _slot_payload().model_copy(update={"request_key": "same-request"})
        first, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, payload
        )
        _upload(db_session, slots[0])
        replay, recovered = capture_sessions.create_capture_upload_slots(
            db_session, owner, payload
        )
        assert replay.id == first.id
        assert recovered[0].id == slots[0].id
        assert recovered[0].state == CaptureUploadSlotState.UPLOADED

    def test_request_key_is_owner_scoped(self, db_session, make_user):
        payload = _slot_payload().model_copy(update={"request_key": "same-request"})
        first, _ = capture_sessions.create_capture_upload_slots(
            db_session, make_user(superuser=True), payload
        )
        second, _ = capture_sessions.create_capture_upload_slots(
            db_session, make_user(superuser=True), payload
        )
        assert first.id != second.id

    def test_reusing_key_with_changed_files_is_a_conflict(self, db_session, make_user):
        owner = make_user(superuser=True)
        payload = _slot_payload().model_copy(update={"request_key": "same-request"})
        capture_sessions.create_capture_upload_slots(db_session, owner, payload)
        changed = _slot_payload(b"different").model_copy(
            update={"request_key": "same-request"}
        )
        with pytest.raises(OperationError, match="capture_request_conflict"):
            capture_sessions.create_capture_upload_slots(db_session, owner, changed)

    def test_lost_finalize_response_can_be_retried(self, db_session, make_user):
        owner = make_user(superuser=True)
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        _upload(db_session, slots[0])
        first = capture_sessions.finalize_capture_upload(db_session, owner, row.id)
        second = capture_sessions.finalize_capture_upload(db_session, owner, row.id)
        assert first.id == second.id
        assert second.state == InboxItemState.REVIEW

    def test_incremental_capture_requires_every_selected_file(
        self, db_session, make_user
    ):
        from app.schemas.inbox import CaptureSessionCreate

        owner = make_user(superuser=True)
        declaration = _slot_payload().files[0]
        payload = CaptureSessionCreate.model_validate(
            {
                "request_key": "incremental",
                "source_url": _slot_payload().source_url,
                "capture_source": _capture_source(),
                "files": [
                    {
                        "id": declaration.id,
                        "name": declaration.filename,
                        "file_type": "3mf",
                        "size": None,
                    },
                    {
                        "id": "second",
                        "name": "second.stl",
                        "file_type": "stl",
                        "size": None,
                    },
                ],
            }
        )
        row = capture_sessions.start_capture_session(db_session, owner, payload)
        assert views.capture_recovery(db_session, owner, row.id).recoverable
        slot = capture_sessions.declare_capture_file(
            db_session, owner, row.id, declaration
        )
        _upload(db_session, slot)
        assert (
            capture_sessions.start_capture_session(db_session, owner, payload).id
            == row.id
        )
        recovery = views.capture_recovery(db_session, owner, row.id)
        assert recovery.slots[0].state == "uploaded"
        assert recovery.expires_at is not None
        with pytest.raises(OperationError, match="capture_upload_slots_incomplete"):
            capture_sessions.finalize_capture_upload(db_session, owner, row.id)

    def test_recovery_does_not_reveal_another_owners_capture(
        self, db_session, make_user
    ):
        owner = make_user(superuser=True)
        stranger = make_user(superuser=True)
        row, _ = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        with pytest.raises(OperationError, match="pending_import_not_found"):
            views.capture_recovery(db_session, stranger, row.id)
        assert views.capture_source_status(db_session, stranger, row.source_url) == []
        assert (
            views.capture_source_status(db_session, owner, row.source_url)[0].id
            == row.id
        )

    def test_resolver_leaves_browser_transfers_to_the_browser(
        self, db_session, make_user
    ):
        from app.schemas.inbox import CaptureSessionCreate

        owner = make_user(superuser=True)
        payload = CaptureSessionCreate.model_validate(
            {
                "request_key": "browser-owned",
                "source_url": _slot_payload().source_url,
                "capture_source": _capture_source(),
                "files": [
                    {"id": "one", "name": "one.stl", "file_type": "stl", "size": None},
                ],
            }
        )
        row = capture_sessions.start_capture_session(db_session, owner, payload)
        pending = inbox_jobs.ResolveSource().pending(db_session, now=utcnow(), limit=20)
        assert f"inbox_item/{row.id}" not in [work.subject_key for work in pending]
        assert resolution._begin_resolve(row.id) == (False, None, None)

    def test_expired_uploaded_slots_cannot_be_finalized(self, db_session, make_user):
        owner = make_user(superuser=True)
        row, slots = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        _upload(db_session, slots[0])
        lease = db_session.exec(
            select(StagingLease).where(
                StagingLease.capture_upload_slot_id == slots[0].id
            )
        ).one()
        lease.expires_at = utcnow() - timedelta(seconds=1)
        db_session.add(lease)
        db_session.commit()
        with pytest.raises(OperationError, match="staging_expired"):
            capture_sessions.finalize_capture_upload(db_session, owner, row.id)
        db_session.refresh(row)
        assert row.state == InboxItemState.CAPTURED

    @pytest.mark.parametrize(
        "filename", ["../outside.stl", "folder/part.stl", "folder\\part.stl", ".", ".."]
    )
    def test_incremental_capture_rejects_path_filenames(
        self, db_session, make_user, filename
    ):
        from app.schemas.inbox import CaptureSessionCreate

        payload = CaptureSessionCreate.model_validate(
            {
                "request_key": "unsafe-name",
                "source_url": _slot_payload().source_url,
                "capture_source": _capture_source(),
                "files": [
                    {"id": "one", "name": filename, "file_type": "stl", "size": None},
                ],
            }
        )
        with pytest.raises(ValueError, match="invalid_capture_filename"):
            capture_sessions.start_capture_session(
                db_session, make_user(superuser=True), payload
            )
        assert (
            db_session.exec(
                select(InboxItem).where(InboxItem.capture_request_key == "unsafe-name")
            ).all()
            == []
        )

    def test_abandoned_empty_capture_session_expires(self, db_session, make_user):
        from app.schemas.inbox import CaptureSessionCreate

        payload = CaptureSessionCreate.model_validate(
            {
                "request_key": "abandoned",
                "source_url": _slot_payload().source_url,
                "capture_source": _capture_source(),
                "files": [
                    {"id": "one", "name": "one.stl", "file_type": "stl", "size": None},
                ],
            }
        )
        row = capture_sessions.start_capture_session(
            db_session, make_user(superuser=True), payload
        )
        row.created_at = utcnow() - timedelta(days=365)
        db_session.add(row)
        db_session.commit()
        disposal.prune_expired_browser_leases()
        db_session.refresh(row)
        assert (row.state, row.error_code, row.retryable) == (
            InboxItemState.FAILED,
            "staging_expired",
            False,
        )

    def test_source_status_matches_the_publication_across_locales(
        self, db_session, make_user
    ):
        owner = make_user(superuser=True)
        row, _ = capture_sessions.create_capture_upload_slots(
            db_session, owner, _slot_payload()
        )
        matches = views.capture_source_status(
            db_session,
            owner,
            "https://makerworld.com/es/models/1234-renamed?from=recommend#profileId-1",
        )
        assert [match.id for match in matches] == [row.id]
        assert (
            views.capture_source_status(
                db_session, owner, "https://makerworld.com/es/models/12345-other"
            )
            == []
        )


class TestCaptureSessionMetadata:
    def test_recovery_keeps_the_first_snapshot_when_provider_estimates_change(
        self, db_session, make_user
    ):
        from app.schemas.inbox import CaptureSessionCreate

        owner = make_user(superuser=True)
        raw = {
            "request_key": "stable-profile-request",
            "source_url": _slot_payload().source_url,
            "capture_source": _capture_source(),
            "schema_version": 3,
            "files": [
                {
                    "id": "profile",
                    "name": "profile.3mf",
                    "file_type": "other",
                    "size": None,
                }
            ],
            "profiles": {
                "profile": {
                    "id": "profile",
                    "name": "First name",
                    "origin": "provider",
                    "estimated_seconds": 300,
                }
            },
        }
        first = capture_sessions.start_capture_session(
            db_session, owner, CaptureSessionCreate.model_validate(raw)
        )
        raw["profiles"]["profile"]["estimated_seconds"] = 600
        raw["title"] = "Provider changed the page title"
        replay = capture_sessions.start_capture_session(
            db_session, owner, CaptureSessionCreate.model_validate(raw)
        )
        assert replay.id == first.id
        assert (
            json.loads(replay.manifest_json)["profiles"]["profile"]["estimated_seconds"]
            == 300
        )

    def test_oversized_declaration_does_not_reserve_staging(
        self, db_session, make_user
    ):
        from app.core.config import settings
        from app.schemas.inbox import CaptureSessionCreate

        owner = make_user(superuser=True)
        declaration = _slot_payload().files[0]
        payload = CaptureSessionCreate.model_validate(
            {
                "request_key": "oversized",
                "source_url": _slot_payload().source_url,
                "capture_source": _capture_source(),
                "files": [
                    {
                        "id": declaration.id,
                        "name": declaration.filename,
                        "file_type": "other",
                        "size": None,
                    }
                ],
            }
        )
        row = capture_sessions.start_capture_session(db_session, owner, payload)
        with pytest.raises(ValueError, match="file_too_large"):
            capture_sessions.declare_capture_file(
                db_session,
                owner,
                row.id,
                declaration.model_copy(
                    update={"size_bytes": settings.max_upload_bytes + 1}
                ),
            )
        assert views.capture_recovery(db_session, owner, row.id).slots == []


class TestIncrementalCaptureOptions:
    def test_retains_collection_suggestions(
        self, db_session, make_user, make_collection
    ):
        from app.schemas.inbox import CaptureSessionCreate

        user = make_user(superuser=True)
        collection = make_collection("Suggested")
        source = _slot_payload()
        payload = CaptureSessionCreate.model_validate(
            {
                "request_key": "suggested-destination",
                "source_url": source.source_url,
                "capture_source": _capture_source(),
                "collection_id": collection.id,
                "tags": ["assembly", "desk"],
                "files": [
                    {"id": "part", "name": "part.stl", "file_type": "stl", "size": None}
                ],
            }
        )
        item = capture_sessions.start_capture_session(db_session, user, payload)
        assert item.target_collection_id == collection.id
        assert json.loads(item.requested_tags_json) == ["assembly", "desk"]

    def test_refuses_an_inaccessible_suggestion(
        self, db_session, make_user, make_collection
    ):
        from app.schemas.inbox import CaptureSessionCreate

        user = make_user()
        private = make_collection("Private")
        source = _slot_payload()
        payload = CaptureSessionCreate.model_validate(
            {
                "request_key": "private-destination",
                "source_url": source.source_url,
                "capture_source": _capture_source(),
                "collection_id": private.id,
                "files": [
                    {"id": "part", "name": "part.stl", "file_type": "stl", "size": None}
                ],
            }
        )
        with pytest.raises(OperationError):
            capture_sessions.start_capture_session(db_session, user, payload)
        assert (
            db_session.exec(
                select(InboxItem).where(
                    InboxItem.capture_request_key == "private-destination"
                )
            ).first()
            is None
        )

    def test_preserves_the_first_suggestion_on_replay(
        self, db_session, make_user, make_collection
    ):
        from app.schemas.inbox import CaptureSessionCreate

        user = make_user(superuser=True)
        source = _slot_payload()
        first_collection = make_collection("First")
        second_collection = make_collection("Second")
        payload = CaptureSessionCreate.model_validate(
            {
                "request_key": "stable-destination",
                "source_url": source.source_url,
                "capture_source": _capture_source(),
                "collection_id": first_collection.id,
                "files": [
                    {"id": "part", "name": "part.stl", "file_type": "stl", "size": None}
                ],
            }
        )
        first = capture_sessions.start_capture_session(db_session, user, payload)
        replay = capture_sessions.start_capture_session(
            db_session,
            user,
            payload.model_copy(update={"collection_id": second_collection.id}),
        )
        assert replay.id == first.id
        assert replay.target_collection_id == first_collection.id


class TestIncrementalCaptureCover:
    @pytest.mark.parametrize("replay_cover", [True, False])
    def test_recovers_the_original_cover_slot(
        self, db_session, make_user, replay_cover
    ):
        from app.schemas.inbox import CaptureSessionCreate

        owner = make_user(superuser=True)
        payload = CaptureSessionCreate.model_validate(
            {
                "request_key": "cover-recovery",
                "source_url": _slot_payload().source_url,
                "capture_source": _capture_source(),
                "files": [
                    {"id": "part", "name": "part.stl", "file_type": "stl", "size": None}
                ],
                "cover": {
                    "id": "cover",
                    "filename": "cover.png",
                    "media_type": "image/png",
                    "size_bytes": 3,
                    "sha256": hashlib.sha256(b"png").hexdigest(),
                },
            }
        )
        first = capture_sessions.start_capture_session(db_session, owner, payload)
        first_slots = views.capture_recovery(db_session, owner, first.id).slots
        replay = capture_sessions.start_capture_session(
            db_session,
            owner,
            payload if replay_cover else payload.model_copy(update={"cover": None}),
        )
        slots = views.capture_recovery(db_session, owner, replay.id).slots
        assert first.id == replay.id
        assert len(slots) == 1
        assert slots[0].id == first_slots[0].id
        assert slots[0].role == "cover"
        assert slots[0].source_file_id is None
        assert slots[0].state == "pending"
        assert (
            db_session.exec(
                select(StagingLease).where(
                    StagingLease.capture_upload_slot_id == slots[0].id
                )
            )
            .one()
            .size_bytes
            == 3
        )

    def test_refuses_replacing_the_reserved_cover(self, db_session, make_user):
        from app.schemas.inbox import CaptureSessionCreate

        owner = make_user(superuser=True)
        payload = CaptureSessionCreate.model_validate(
            {
                "request_key": "cover-conflict",
                "source_url": _slot_payload().source_url,
                "capture_source": _capture_source(),
                "files": [
                    {"id": "part", "name": "part.stl", "file_type": "stl", "size": None}
                ],
                "cover": {
                    "id": "cover",
                    "filename": "cover.png",
                    "media_type": "image/png",
                    "size_bytes": 3,
                    "sha256": hashlib.sha256(b"png").hexdigest(),
                },
            }
        )
        item = capture_sessions.start_capture_session(db_session, owner, payload)
        changed = payload.model_copy(
            update={
                "cover": payload.cover.model_copy(
                    update={"sha256": hashlib.sha256(b"new").hexdigest()}
                )
            }
        )
        with pytest.raises(OperationError, match="capture_request_conflict"):
            capture_sessions.start_capture_session(db_session, owner, changed)
        assert len(views.capture_recovery(db_session, owner, item.id).slots) == 1

    @pytest.mark.parametrize(
        "field,value",
        [("size_bytes", 15 * 1024 * 1024 + 1), ("media_type", "text/html")],
    )
    def test_refuses_invalid_covers_before_reserving(
        self, db_session, make_user, field, value
    ):
        from app.schemas.inbox import CaptureSessionCreate

        owner = make_user(superuser=True)
        payload = CaptureSessionCreate.model_validate(
            {
                "request_key": "invalid-cover",
                "source_url": _slot_payload().source_url,
                "capture_source": _capture_source(),
                "files": [
                    {"id": "part", "name": "part.stl", "file_type": "stl", "size": None}
                ],
                "cover": {
                    "id": "cover",
                    "filename": "cover.png",
                    "media_type": "image/png",
                    "size_bytes": 3,
                    "sha256": hashlib.sha256(b"png").hexdigest(),
                    field: value,
                },
            }
        )
        with pytest.raises(ValueError, match="invalid_cover_image"):
            capture_sessions.start_capture_session(db_session, owner, payload)
        assert (
            db_session.exec(
                select(InboxItem).where(
                    InboxItem.capture_request_key == "invalid-cover"
                )
            ).first()
            is None
        )


@pytest.fixture
def incremental_capture(db_session, make_user):
    from app.schemas.inbox import CaptureSessionCreate

    owner = make_user(superuser=True)
    declaration = _slot_payload().files[0]
    payload = CaptureSessionCreate.model_validate(
        {
            "request_key": "declaration-recovery",
            "source_url": _slot_payload().source_url,
            "capture_source": _capture_source(),
            "files": [
                {
                    "id": declaration.id,
                    "name": declaration.filename,
                    "file_type": "other",
                    "size": None,
                }
            ],
        }
    )
    row = capture_sessions.start_capture_session(db_session, owner, payload)
    return owner, row, declaration


class TestDeclareCaptureFile:
    def test_reuses_an_unchanged_file_declaration(
        self, db_session, incremental_capture
    ):
        owner, row, declaration = incremental_capture
        original = capture_sessions.declare_capture_file(
            db_session, owner, row.id, declaration
        )

        replay = capture_sessions.declare_capture_file(
            db_session, owner, row.id, declaration
        )

        assert replay.id == original.id
        assert [
            slot.id for slot in views.capture_recovery(db_session, owner, row.id).slots
        ] == [original.id]

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({"sha256": "f" * 64}, id="digest"),
            pytest.param({"size_bytes": 1}, id="size"),
            pytest.param({"media_type": "application/zip"}, id="media-type"),
        ],
    )
    def test_refuses_a_changed_file_declaration(
        self, db_session, incremental_capture, change
    ):
        owner, row, declaration = incremental_capture
        original = capture_sessions.declare_capture_file(
            db_session, owner, row.id, declaration
        )

        with pytest.raises(OperationError, match="capture_request_conflict"):
            capture_sessions.declare_capture_file(
                db_session, owner, row.id, declaration.model_copy(update=change)
            )

        assert (
            db_session.get(CaptureUploadSlot, original.id).sha256 == declaration.sha256
        )

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({"id": "unselected"}, id="identity"),
            pytest.param({"filename": "other.stl"}, id="filename"),
        ],
    )
    def test_refuses_a_file_outside_the_original_selection(
        self, db_session, incremental_capture, change
    ):
        owner, row, declaration = incremental_capture

        with pytest.raises(OperationError, match="capture_request_conflict"):
            capture_sessions.declare_capture_file(
                db_session, owner, row.id, declaration.model_copy(update=change)
            )

        assert db_session.exec(select(CaptureUploadSlot)).all() == []

    def test_refuses_declaration_after_capture_review(
        self, db_session, incremental_capture
    ):
        owner, row, declaration = incremental_capture
        row.state = InboxItemState.REVIEW
        db_session.add(row)
        db_session.commit()

        with pytest.raises(OperationError, match="capture_upload_not_finalizable"):
            capture_sessions.declare_capture_file(
                db_session, owner, row.id, declaration
            )

        assert db_session.exec(select(CaptureUploadSlot)).all() == []

    def test_refuses_a_declaration_after_staging_expiry(
        self, db_session, incremental_capture
    ):
        from datetime import UTC, datetime

        owner, row, declaration = incremental_capture
        row.created_at = datetime(2020, 1, 1, tzinfo=UTC)
        db_session.add(row)
        db_session.commit()

        with pytest.raises(OperationError, match="staging_expired"):
            capture_sessions.declare_capture_file(
                db_session, owner, row.id, declaration
            )

        assert db_session.exec(select(CaptureUploadSlot)).all() == []

    def test_refuses_declaration_by_another_administrator(
        self, db_session, incremental_capture, make_user
    ):
        _, row, declaration = incremental_capture
        outsider = make_user(superuser=True)

        with pytest.raises(OperationError, match="pending_import_not_found"):
            capture_sessions.declare_capture_file(
                db_session, outsider, row.id, declaration
            )

        assert db_session.exec(select(CaptureUploadSlot)).all() == []


class TestGalleryCaptureRecovery:
    def test_recovers_gallery_capture(self, db_session, make_user):
        from app.modules.ingestion.inbox import capture_sessions, views
        from app.schemas.inbox import CaptureSessionCreate, CaptureUploadFileDeclaration
        from tests.factories.capture import DEFAULT_SOURCE_URL, capture_source

        owner = make_user(superuser=True)
        payload = CaptureSessionCreate.model_validate(
            {
                "request_key": "gallery-recovery",
                "source_url": DEFAULT_SOURCE_URL,
                "capture_source": capture_source(),
                "files": [{"id": "part", "name": "part.stl", "file_type": "stl"}],
                "gallery": [
                    {"id": str(i) * 64, "name": f"photo-{i}.png"} for i in range(3)
                ],
            }
        )
        first = capture_sessions.start_capture_session(db_session, owner, payload)
        replay = capture_sessions.start_capture_session(db_session, owner, payload)
        for index, image in enumerate(payload.gallery):
            capture_sessions.declare_capture_image(
                db_session,
                owner,
                first.id,
                index,
                CaptureUploadFileDeclaration(
                    id=image.id,
                    filename=image.name,
                    media_type="image/png",
                    size_bytes=20,
                    sha256=str(index) * 64,
                ),
            )
        receipt = views.capture_recovery(db_session, owner, first.id)
        assert replay.id == first.id
        assert sorted(slot.image_position for slot in receipt.slots) == [0, 1, 2]
        assert {slot.filename for slot in receipt.slots} == {
            f"photo-{i}.png" for i in range(3)
        }

    def test_rejects_changed_gallery_on_replay(self, db_session, make_user):
        import pytest

        from app.core.errors import OperationError
        from app.modules.ingestion.inbox import capture_sessions
        from app.schemas.inbox import CaptureSessionCreate
        from tests.factories.capture import DEFAULT_SOURCE_URL, capture_source

        owner = make_user(superuser=True)
        raw = {
            "request_key": "gallery-conflict",
            "source_url": DEFAULT_SOURCE_URL,
            "capture_source": capture_source(),
            "files": [{"id": "part", "name": "part.stl", "file_type": "stl"}],
            "gallery": [{"id": "a" * 64, "name": "photo.png"}],
        }
        first = capture_sessions.start_capture_session(
            db_session, owner, CaptureSessionCreate.model_validate(raw)
        )
        raw["gallery"][0]["id"] = "b" * 64
        with pytest.raises(OperationError, match="capture_request_conflict"):
            capture_sessions.start_capture_session(
                db_session, owner, CaptureSessionCreate.model_validate(raw)
            )
        assert first.gallery_json == '[{"id": "' + "a" * 64 + '", "name": "photo.png"}]'
