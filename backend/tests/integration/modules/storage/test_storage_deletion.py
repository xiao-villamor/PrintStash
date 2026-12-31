"""The delete outbox: authorize a deletion in the database, remove the bytes later.

Deleting a blob and deleting its row cannot be one atomic act — the database and the
object store are separate systems, and whichever goes first can leave the other wrong. So
PrintStash never deletes bytes inside a request. It writes a **delete intent** that names
the exact receipt it is authorized to remove, inside the caller's transaction, and a
separate pass acts on it afterwards. A rollback therefore takes the authorization with it
and leaves the bytes and their ownership proof intact.

"The exact receipt" is what makes it safe to run later. An intent carries the token, size,
etag, device and inode of the object as it was when ownership was recorded, and the pass
re-verifies all of it before removing anything. If the object has changed since — someone
replaced it, or the key was reused — the intent is **blocked**, not completed, because a
key alone does not prove the bytes are still ours to delete.

The three outcomes are reported separately for that reason: completed, pending (worth
retrying), and blocked (needs a human).
"""

from __future__ import annotations

import hashlib
from dataclasses import replace

import pytest
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import OwnedStorageObject, StorageDeleteIntent, StorageObjectState
from app.modules.administration import audit
from app.modules.storage import storage_deletion as storage_deletion_service
from app.modules.storage.storage_backend.contracts import (
    CreationReceipt,
    StorageBackend,
    StorageTier,
)
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_deletion import (
    DeleteIntentResult,
    cleanup_status,
    enqueue_creation_receipt,
    enqueue_owned_key,
    enqueue_prevalidated_receipt,
    process_storage_delete_intents,
    receipt_deletion_tier,
    record_legacy_blocked_intent,
    reopen_misrouted_backup_intent,
)
from app.modules.storage.storage_ownership import (
    UnsafeStorageDeleteError,
    provider_ref_for_backend,
    record_creation,
)
from app.modules.storage.storage_publication import ReceiptReclaimResult


@pytest.fixture
def owned(db_session: Session):
    """Write bytes and record ownership of them, the way ingestion does."""
    made = {"n": 0}

    def build(
        data: bytes = b"owned-bytes", *, sha256: str | None = None
    ) -> tuple[str, object]:
        made["n"] += 1
        backend = get_backend()
        key = backend.blob_key("deletion", made["n"], "object.bin")
        receipt = backend.create_bytes(data, key)
        record_creation(
            db_session,
            receipt,
            object_kind="artifact",
            sha256=sha256,
            provider_ref=provider_ref_for_backend(backend, namespace=receipt.namespace),
        )
        db_session.commit()
        return key, receipt

    return build


def _intents(session: Session) -> list[StorageDeleteIntent]:
    session.expire_all()
    return list(session.exec(select(StorageDeleteIntent)).all())


class TestEnqueueOwnedKey:
    def test_same_key_from_another_provider_is_not_authorized(
        self, db_session: Session, owned
    ) -> None:
        key, receipt = owned()
        db_session.delete(
            db_session.exec(
                select(OwnedStorageObject).where(OwnedStorageObject.key == key)
            ).one()
        )
        db_session.commit()
        db_session.add(
            OwnedStorageObject(
                backend=receipt.backend,
                namespace=receipt.namespace,
                key=key,
                object_kind="artifact",
                state=StorageObjectState.COMMITTED,
                token=receipt.token,
                size_bytes=receipt.size,
                provider_ref="foreign-provider",
            )
        )
        db_session.commit()

        assert enqueue_owned_key(db_session, get_backend(), key) is False
        assert db_session.exec(
            select(OwnedStorageObject).where(
                OwnedStorageObject.key == key,
                OwnedStorageObject.provider_ref == "foreign-provider",
            )
        ).one()

    def test_authorizes_the_deletion_of_a_key_it_owns(
        self, db_session: Session, owned
    ) -> None:
        key, _receipt = owned()

        enqueued = enqueue_owned_key(db_session, get_backend(), key)
        db_session.commit()

        assert enqueued is True
        assert [intent.key for intent in _intents(db_session)] == [key]

    def test_leaves_the_bytes_alone(self, db_session: Session, owned) -> None:
        key, _receipt = owned()

        enqueue_owned_key(db_session, get_backend(), key)
        db_session.commit()

        # Authorization is not deletion; the pass removes the bytes later.
        assert get_backend().exists(key)

    def test_reports_a_key_it_does_not_own(self, db_session: Session) -> None:
        get_backend().write_bytes(b"not ours", "deletion/unowned.bin")

        assert (
            enqueue_owned_key(db_session, get_backend(), "deletion/unowned.bin")
            is False
        )

    def test_reports_a_key_whose_bytes_have_changed(
        self, db_session: Session, owned
    ) -> None:
        key, _receipt = owned()
        direct = get_backend().direct_path(key)
        assert direct is not None
        direct.write_bytes(b"replaced by somebody else")

        # A key alone does not prove the bytes are still ours.
        assert enqueue_owned_key(db_session, get_backend(), key) is False

    def test_refuses_a_key_it_does_not_own_when_proof_is_required(
        self, db_session: Session
    ) -> None:
        backend = get_backend()
        key = backend.blob_key("unowned-required", 1, "object.bin")
        backend.write_bytes(b"not ours", key)

        # A caller that says "prove it" gets an exception, not a quiet False —
        # a purge must not report success for bytes it never authorized.
        with pytest.raises(
            UnsafeStorageDeleteError, match="storage_ownership_unverified"
        ):
            enqueue_owned_key(db_session, backend, key, required_proof=True)

    def test_refuses_to_delete_without_verifiable_proof(
        self, db_session: Session, owned, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        key, _receipt = owned()

        def unverifiable(*_args: object, **_kwargs: object):
            raise OSError("storage unreachable")

        monkeypatch.setattr(get_backend(), "creation_matches", unverifiable)

        with pytest.raises(
            UnsafeStorageDeleteError, match="storage_verification_failed"
        ):
            enqueue_owned_key(db_session, get_backend(), key, required_proof=True)

    def test_reports_a_failed_verification_when_proof_is_not_required(
        self, db_session: Session, owned, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        key, _receipt = owned()

        def unverifiable(*_args: object, **_kwargs: object):
            raise OSError("storage unreachable")

        monkeypatch.setattr(get_backend(), "creation_matches", unverifiable)

        # A background sweep must not fail the whole pass over one unreachable
        # object; it just does not authorize that one.
        assert enqueue_owned_key(db_session, get_backend(), key) is False

    def test_guarded_deletion_requires_hash_evidence(
        self, db_session: Session, owned
    ) -> None:
        key, _receipt = owned()

        with pytest.raises(UnsafeStorageDeleteError, match="storage_hash_unavailable"):
            enqueue_owned_key(
                db_session,
                get_backend(),
                key,
                required_proof=True,
                allow_unverified=True,
            )

    def test_guarded_deletion_authorizes_matching_hash(
        self, db_session: Session, owned
    ) -> None:
        data = b"guarded-owned-bytes"
        digest = hashlib.sha256(data).hexdigest()
        key, _receipt = owned(data, sha256=digest)

        assert enqueue_owned_key(
            db_session,
            get_backend(),
            key,
            required_proof=True,
            allow_unverified=True,
        )
        db_session.commit()

        intent = _intents(db_session)[0]
        assert intent.sha256 == digest

    def test_persists_authorization_actor(
        self, db_session: Session, owned, make_user
    ) -> None:
        key, _receipt = owned()
        actor = make_user("deletion-authorizer")
        assert actor.id is not None
        audit.set_audit_context(actor_id=actor.id, ip="127.0.0.1")
        try:
            assert enqueue_owned_key(db_session, get_backend(), key)
            db_session.commit()
        finally:
            audit.clear_audit_context()

        intent = _intents(db_session)[0]
        assert intent.authorized_actor_id == actor.id
        assert intent.authorized_at is not None

    def test_guarded_deletion_rejects_mismatched_hash(
        self, db_session: Session, owned
    ) -> None:
        data = b"guarded-owned-bytes"
        digest = hashlib.sha256(data).hexdigest()
        key, _receipt = owned(data, sha256=digest)
        direct = get_backend().direct_path(key)
        assert direct is not None
        replacement = b"x" * len(data)
        direct.write_bytes(replacement)

        with pytest.raises(
            UnsafeStorageDeleteError, match="storage_ownership_unverified"
        ):
            enqueue_owned_key(
                db_session,
                get_backend(),
                key,
                required_proof=True,
                allow_unverified=True,
            )

        assert direct.read_bytes() == replacement


class TestEnqueueCreationReceipt:
    def test_authorizes_the_deletion_of_an_exact_receipt(
        self, db_session: Session, owned
    ) -> None:
        key, receipt = owned()

        intent = enqueue_creation_receipt(db_session, get_backend(), receipt)
        db_session.commit()

        assert intent.key == key

    def test_returns_the_intent_it_already_wrote(
        self, db_session: Session, owned
    ) -> None:
        _key, receipt = owned()
        first = enqueue_creation_receipt(db_session, get_backend(), receipt)
        db_session.commit()

        second = enqueue_creation_receipt(db_session, get_backend(), receipt)

        # A retried request must not queue the same deletion twice.
        assert second.id == first.id
        assert len(_intents(db_session)) == 1

    def test_refuses_a_receipt_the_object_no_longer_matches(
        self, db_session: Session, owned
    ) -> None:
        key, receipt = owned()
        direct = get_backend().direct_path(key)
        assert direct is not None
        direct.write_bytes(b"replaced by somebody else")

        with pytest.raises(
            UnsafeStorageDeleteError, match="storage_object_no_longer_matches_receipt"
        ):
            enqueue_creation_receipt(db_session, get_backend(), receipt)


class TestEnqueuePrevalidatedReceipt:
    def test_authorizes_receipt_verified_deletion_by_default(
        self, db_session: Session, owned
    ) -> None:
        _key, receipt = owned()

        intent = enqueue_prevalidated_receipt(
            db_session, receipt, object_kind="capture_upload_slot", sha256=None
        )

        assert intent.authorization_mode == "verified"

    def test_authorizes_guarded_deletion_of_the_hashed_bytes(
        self, db_session: Session, owned
    ) -> None:
        data = b"guarded-bytes"
        key, receipt = owned(data)
        sha256 = hashlib.sha256(data).hexdigest()
        backend = get_backend()
        receipt = replace(
            receipt,
            provider_ref=provider_ref_for_backend(backend, namespace=receipt.namespace),
        )

        intent = enqueue_prevalidated_receipt(
            db_session,
            receipt,
            object_kind="capture_upload_slot",
            sha256=sha256,
            authorization=StorageTier.GUARDED,
        )
        db_session.commit()

        assert (intent.authorization_mode, intent.sha256) == ("guarded", sha256)
        assert process_storage_delete_intents().completed == 1
        assert not get_backend().exists(key)

    def test_refuses_guarded_deletion_without_a_hash(
        self, db_session: Session, owned
    ) -> None:
        _key, receipt = owned()

        with pytest.raises(UnsafeStorageDeleteError, match="storage_hash_unavailable"):
            enqueue_prevalidated_receipt(
                db_session,
                receipt,
                object_kind="capture_upload_slot",
                sha256=None,
                authorization=StorageTier.GUARDED,
            )
        assert _intents(db_session) == []

    def test_refuses_unguarded_deletion(self, db_session: Session, owned) -> None:
        _key, receipt = owned()

        with pytest.raises(
            UnsafeStorageDeleteError, match="storage_guarded_delete_unsupported"
        ):
            enqueue_prevalidated_receipt(
                db_session,
                receipt,
                object_kind="capture_upload_slot",
                sha256=hashlib.sha256(b"owned-bytes").hexdigest(),
                authorization=StorageTier.UNGUARDED,
            )
        assert _intents(db_session) == []


class TestReceiptDeletionTier:
    def test_receipts_prove_objects_on_storage_with_file_identity(
        self, local_storage
    ) -> None:
        assert receipt_deletion_tier(get_backend()) is StorageTier.VERIFIED

    def test_content_proves_objects_on_storage_without_file_identity(
        self, storage_without_file_identity
    ) -> None:
        assert (
            receipt_deletion_tier(storage_without_file_identity) is StorageTier.GUARDED
        )


class TestRecordLegacyBlockedIntent:
    def test_same_receipt_tuple_remains_distinct_across_providers(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        refs = iter(("a" * 64, "b" * 64))
        monkeypatch.setattr(
            storage_deletion_service,
            "provider_ref_for_backend",
            lambda *_args, **_kwargs: next(refs),
        )
        backend = get_backend()
        key = backend.blob_key("legacy-provider-sibling", 1, "object.stl")

        first = record_legacy_blocked_intent(
            db_session,
            backend,
            key=key,
            size_bytes=12,
            sha256="c" * 64,
            object_kind="legacy_artifact",
        )
        second = record_legacy_blocked_intent(
            db_session,
            backend,
            key=key,
            size_bytes=12,
            sha256="c" * 64,
            object_kind="legacy_artifact",
        )
        db_session.commit()

        assert first.id != second.id
        assert {intent.provider_ref for intent in _intents(db_session)} == {
            "a" * 64,
            "b" * 64,
        }


class TestProcessStorageDeleteIntents:
    @pytest.mark.parametrize("evidence", ["correct", "incorrect", "missing"])
    def test_historical_local_uuid_requires_saved_digest(
        self, db_session, owned, evidence
    ):
        digest = hashlib.sha256(b"same").hexdigest()
        key, _ = owned(b"same", sha256=digest)
        row = db_session.exec(
            select(OwnedStorageObject).where(OwnedStorageObject.key == key)
        ).one()
        row.token = "afbc1a40b55745d28b688442655a1740"
        if evidence == "incorrect":
            row.sha256 = "0" * 64
        if evidence == "missing":
            row.sha256 = None
        db_session.commit()
        backend = get_backend()
        if evidence != "correct":
            assert not enqueue_owned_key(db_session, backend, key)
            assert not _intents(db_session)
            assert backend.read_bytes(key) == b"same"
            return
        assert enqueue_owned_key(db_session, backend, key)
        db_session.commit()
        assert _intents(db_session)[0].token == row.token
        assert process_storage_delete_intents() == DeleteIntentResult(completed=1)
        assert not backend.exists(key)

    def test_recovers_a_previously_blocked_guarded_intent(self, db_session, owned):
        data = b"previously retained bytes"
        key, _receipt = owned(data, sha256=hashlib.sha256(data).hexdigest())
        enqueue_owned_key(db_session, get_backend(), key, allow_unverified=True)
        db_session.commit()
        intent = _intents(db_session)[0]
        intent.status = "blocked"
        intent.last_error = "storage_guarded_delete_unsupported"
        db_session.add(intent)
        db_session.commit()

        result = process_storage_delete_intents()

        assert result == DeleteIntentResult(completed=1)
        assert not get_backend().exists(key)
        assert _intents(db_session)[0].status == "completed"

    def test_preserves_guarded_bytes_changed_after_authorization(
        self, db_session, owned
    ):
        data = b"owned object"
        key, _receipt = owned(data, sha256=hashlib.sha256(data).hexdigest())
        enqueue_owned_key(db_session, get_backend(), key, allow_unverified=True)
        db_session.commit()
        path = get_backend().direct_path(key)
        path.write_bytes(b"x" * len(data))

        result = process_storage_delete_intents()

        assert result == DeleteIntentResult(blocked=1)
        assert path.read_bytes() == b"x" * len(data)

    def test_guarded_reclamation_requires_a_persisted_hash(self, db_session, owned):
        data = b"owned object"
        key, _receipt = owned(data, sha256=hashlib.sha256(data).hexdigest())
        enqueue_owned_key(db_session, get_backend(), key, allow_unverified=True)
        db_session.commit()
        intent = _intents(db_session)[0]
        intent.sha256 = None
        db_session.add(intent)
        db_session.commit()

        result = process_storage_delete_intents()

        assert result == DeleteIntentResult(blocked=1)
        assert get_backend().exists(key)
        assert _intents(db_session)[0].last_error == "storage_hash_unavailable"

    def test_guarded_reclamation_retries_an_io_failure(
        self, db_session, owned, monkeypatch
    ):
        data = b"owned object"
        key, _receipt = owned(data, sha256=hashlib.sha256(data).hexdigest())
        enqueue_owned_key(db_session, get_backend(), key, allow_unverified=True)
        db_session.commit()

        def unavailable(*args, **kwargs):
            raise OSError("disk unavailable")

        monkeypatch.setattr(get_backend(), "reclaim_guarded", unavailable)

        result = process_storage_delete_intents()

        assert result == DeleteIntentResult(pending=1)
        assert get_backend().exists(key)
        intent = _intents(db_session)[0]
        assert intent.status == "retry"
        assert intent.next_attempt_at is not None

    def test_retains_bytes_without_a_safe_guarded_adapter(
        self, db_session, owned, monkeypatch
    ):
        data = b"owned object"
        key, _receipt = owned(data, sha256=hashlib.sha256(data).hexdigest())
        enqueue_owned_key(db_session, get_backend(), key, allow_unverified=True)
        db_session.commit()
        backend = get_backend()
        monkeypatch.setattr(
            backend, "reclaim_guarded", StorageBackend.reclaim_guarded.__get__(backend)
        )

        result = process_storage_delete_intents()

        assert result == DeleteIntentResult(blocked=1)
        assert backend.exists(key)

    def test_restart_blocks_intent_when_provider_destination_changed(
        self, db_session: Session, owned
    ) -> None:
        key, _receipt = owned()
        enqueue_owned_key(db_session, get_backend(), key)
        db_session.commit()
        intent = _intents(db_session)[0]
        assert intent.provider_ref is not None
        intent.provider_ref = "foreign-provider"
        db_session.add(intent)
        db_session.commit()

        result = process_storage_delete_intents()

        assert result.blocked == 1
        assert get_backend().exists(key)
        assert _intents(db_session)[0].last_error == "storage_provider_mismatch"

    def test_records_legacy_bytes_as_a_durable_blocked_intent(
        self, db_session: Session
    ) -> None:
        backend = get_backend()
        key = backend.blob_key("legacy-retained", 1, "old.stl")
        backend.write_bytes(b"legacy bytes", key)

        record_legacy_blocked_intent(
            db_session,
            backend,
            key=key,
            size_bytes=len(b"legacy bytes"),
            sha256=hashlib.sha256(b"legacy bytes").hexdigest(),
            object_kind="legacy_artifact",
        )
        db_session.commit()

        result = process_storage_delete_intents()

        assert result.blocked == 1
        persisted = _intents(db_session)[0]
        assert persisted.status == "blocked"
        assert persisted.authorization_mode == "legacy_unknown"
        assert persisted.quarantine_state == "blocked"
        assert persisted.last_error == "storage_guarded_delete_unsupported"
        assert backend.exists(key)

    @pytest.mark.parametrize(
        ("result", "expected"),
        [
            pytest.param(DeleteIntentResult(), "completed", id="completed"),
            pytest.param(DeleteIntentResult(pending=1), "pending", id="pending"),
            pytest.param(DeleteIntentResult(blocked=1), "blocked", id="blocked"),
            pytest.param(
                DeleteIntentResult(completed=1, blocked=1), "partial", id="partial"
            ),
        ],
    )
    def test_classifies_the_exact_cleanup_result(
        self, result: DeleteIntentResult, expected: str
    ) -> None:
        assert cleanup_status(result) == expected

    def test_removes_the_bytes_it_was_authorized_to_remove(
        self, db_session: Session, owned
    ) -> None:
        key, _receipt = owned()
        enqueue_owned_key(db_session, get_backend(), key)
        db_session.commit()

        result = process_storage_delete_intents()

        assert result.completed == 1
        assert not get_backend().exists(key)

    def test_reports_nothing_to_do_when_the_outbox_is_empty(self) -> None:
        result = process_storage_delete_intents()

        assert result == type(result)()

    def test_blocks_an_intent_written_for_a_different_backend(
        self, db_session: Session, owned
    ) -> None:
        key, _receipt = owned()
        enqueue_owned_key(db_session, get_backend(), key)
        db_session.commit()
        intent = _intents(db_session)[0]
        intent.backend = "s3"
        db_session.add(intent)
        db_session.commit()

        result = process_storage_delete_intents()

        # An intent recorded against S3 must never be executed against the local
        # disk, where the same key means completely different bytes.
        assert result.blocked == 1
        assert get_backend().exists(key)

    def test_says_why_it_blocked_a_backend_mismatch(
        self, db_session: Session, owned
    ) -> None:
        key, _receipt = owned()
        enqueue_owned_key(db_session, get_backend(), key)
        db_session.commit()
        intent = _intents(db_session)[0]
        intent.backend = "s3"
        db_session.add(intent)
        db_session.commit()

        process_storage_delete_intents()

        assert _intents(db_session)[0].last_error == "storage_backend_mismatch"

    def test_blocks_an_object_that_changed_after_it_was_authorized(
        self, db_session: Session, owned
    ) -> None:
        key, _receipt = owned()
        enqueue_owned_key(db_session, get_backend(), key)
        db_session.commit()
        direct = get_backend().direct_path(key)
        assert direct is not None
        direct.write_bytes(b"replaced between authorization and deletion")

        result = process_storage_delete_intents()

        assert result.blocked == 1
        assert direct.exists()

    def test_guarded_processing_blocks_intent_without_hash_evidence(
        self, db_session: Session, owned
    ) -> None:
        key, receipt = owned()
        db_session.add(
            StorageDeleteIntent(
                backend=receipt.backend,
                namespace=receipt.namespace,
                key=key,
                object_kind="artifact",
                token=receipt.token,
                size_bytes=receipt.size,
                authorization_mode="guarded",
            )
        )
        db_session.commit()

        result = process_storage_delete_intents(allow_unverified=True)

        assert result.blocked == 1
        assert get_backend().exists(key)
        assert _intents(db_session)[0].last_error == "storage_provider_identity_missing"

    def test_guarded_authorization_survives_restart(
        self, db_session: Session, owned
    ) -> None:
        data = b"guarded-with-proof"
        key, _receipt = owned(data, sha256=hashlib.sha256(data).hexdigest())
        enqueue_owned_key(
            db_session,
            get_backend(),
            key,
            required_proof=True,
            allow_unverified=True,
        )
        db_session.commit()

        # A later worker cannot elevate the durable guarded decision by passing
        # the old compatibility keyword.
        result = process_storage_delete_intents(allow_unverified=False)

        intent = _intents(db_session)[0]
        assert result == DeleteIntentResult(completed=1)
        assert intent.authorization_mode == "guarded"
        assert intent.quarantine_state == "deleted"
        assert not get_backend().exists(key)

    def test_verified_intent_retries_after_worker_crash(
        self, db_session: Session, owned, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        key, _receipt = owned()
        enqueue_owned_key(db_session, get_backend(), key)
        db_session.commit()

        def crash_after_pending(*_args: object, **_kwargs: object) -> bool:
            raise KeyboardInterrupt("worker crashed")

        with monkeypatch.context() as fault:
            fault.setattr(get_backend(), "rollback_create", crash_after_pending)
            with pytest.raises(KeyboardInterrupt):
                process_storage_delete_intents()

        pending = _intents(db_session)[0]
        assert pending.status == "pending"
        assert pending.quarantine_state == "pending"
        assert get_backend().exists(key)

        result = process_storage_delete_intents()

        assert result.completed == 1
        assert not get_backend().exists(key)
        assert _intents(db_session)[0].status == "completed"

    def test_leaves_an_intent_pending_when_the_backend_is_unreachable(
        self, db_session: Session, owned, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        key, _receipt = owned()
        enqueue_owned_key(db_session, get_backend(), key)
        db_session.commit()

        def unreachable(*_args: object, **_kwargs: object):
            raise OSError("storage unreachable")

        monkeypatch.setattr(get_backend(), "rollback_create", unreachable)

        result = process_storage_delete_intents()

        # Pending, not blocked: a retry may well work.
        assert result.pending == 1

    def test_stops_at_the_limit_it_was_given(self, db_session: Session, owned) -> None:
        for _ in range(3):
            key, _receipt = owned()
            enqueue_owned_key(db_session, get_backend(), key)
        db_session.commit()

        result = process_storage_delete_intents(limit=2)

        assert result.completed == 2


@pytest.fixture(params=["backup-s3", "backup-opendal-s3"])
def backup_intent(
    db_session: Session, request: pytest.FixtureRequest
) -> StorageDeleteIntent:
    """An authorized archive deletion waiting for the owner of its credentials."""
    intent = enqueue_prevalidated_receipt(
        db_session,
        CreationReceipt(
            key="printstash-backups/retired.zip",
            size=4,
            token="captured",
            backend=request.param,
            namespace="bucket/printstash-backups",
            version_id="captured-version",
            provider_ref="saved-profile",
        ),
        object_kind="backup",
        sha256=None,
    )
    db_session.commit()
    return intent


class TestReopenMisroutedBackupIntent:
    def test_clears_what_the_mistaken_block_left(
        self, db_session, make_blocked_backup_deletion
    ):
        intent = make_blocked_backup_deletion(next_attempt_at=utcnow())

        assert reopen_misrouted_backup_intent(db_session, intent.id) is True

        db_session.expire_all()
        reopened = db_session.get(StorageDeleteIntent, intent.id)
        assert (reopened.status, reopened.last_error) == ("pending", None)
        assert reopened.quarantine_state == "none"
        assert reopened.next_attempt_at is None

    @pytest.mark.parametrize(
        "settled",
        [
            pytest.param({"status": "completed"}, id="completed"),
            pytest.param({"status": "pending"}, id="already-reopened"),
            pytest.param({"last_error": "storage_receipt_mismatch"}, id="refused-copy"),
            pytest.param({"backend": "s3"}, id="refused-vault-object"),
        ],
    )
    def test_leaves_any_other_row_unchanged(
        self, db_session, make_blocked_backup_deletion, settled
    ):
        intent = make_blocked_backup_deletion(
            quarantine_state="deleted", next_attempt_at=utcnow(), **settled
        )
        before = intent.model_dump()

        assert reopen_misrouted_backup_intent(db_session, intent.id) is False

        db_session.expire_all()
        kept = db_session.get(StorageDeleteIntent, intent.id)
        assert kept.model_dump() == before


class TestBackupReceiptAuthority:
    """Only the owner of a backup's credentials may settle its deletion."""

    @pytest.mark.parametrize("bound", [False, True], ids=["default", "explicit"])
    def test_a_vault_drain_leaves_a_backup_deletion_to_its_owner(
        self, db_session: Session, backup_intent, bound: bool
    ) -> None:
        backend = get_backend() if bound else None

        result = process_storage_delete_intents(backend=backend)

        assert result == DeleteIntentResult()
        db_session.refresh(backup_intent)
        assert (backup_intent.status, backup_intent.attempts) == ("pending", 0)
        assert backup_intent.quarantine_state == "none"

    def test_a_waiting_backup_never_uses_up_a_vault_batch(
        self, db_session: Session, backup_intent, owned
    ) -> None:
        key, _receipt = owned()
        enqueue_owned_key(db_session, get_backend(), key)
        db_session.commit()

        result = process_storage_delete_intents(limit=1)

        assert result == DeleteIntentResult(completed=1)
        assert not get_backend().exists(key)

    def test_its_owner_receives_the_exact_receipt(
        self, db_session: Session, backup_intent
    ) -> None:
        expected = storage_deletion_service.intent_receipt(backup_intent)
        received: list[CreationReceipt] = []

        def reclaim(receipt: CreationReceipt) -> ReceiptReclaimResult:
            received.append(receipt)
            return ReceiptReclaimResult.REMOVED

        result = process_storage_delete_intents(reclaim_backup=reclaim)

        assert result == DeleteIntentResult(completed=1)
        assert received == [expected]
        db_session.refresh(backup_intent)
        assert backup_intent.status == "completed"
