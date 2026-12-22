"""Which stopped backup deletions an administrator can retry, and why not.

``storage_backend_mismatch`` on a backup row says only that the Vault's own
storage was asked about it. It never proves the copy may go, so the evidence is
read again before the block is lifted, and every other block stays as it is.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlmodel import select

from app.core.errors import OperationError
from app.db.models import AuditLog, OwnedStorageObject, StorageObjectState
from app.modules.backups import backup_destination
from app.modules.backups.backup import blocked_deletions, receipt_cleanup

BACKENDS = ["backup-s3", "backup-opendal-s3"]
ARCHIVE = "printstash-backup-20260101-000000-abc123.tar.gz"


@pytest.fixture
def provider_calls(monkeypatch) -> list[str]:
    """The saved destination answers; every exact delete it receives is listed."""
    calls: list[str] = []

    class Client:
        def delete_object(self, **kwargs) -> None:
            calls.append(kwargs["VersionId"])

    target = receipt_cleanup.targets._BackupS3Target(
        client=Client(), bucket="bucket", signature="test", provider_ref="saved-profile"
    )
    monkeypatch.setattr(
        receipt_cleanup.targets, "_get_backup_s3_target", lambda: target
    )
    return calls


def _snapshot(session, row) -> dict:
    session.expire_all()
    return session.get(type(row), row.id).model_dump()


class TestBlockedBackupDeletions:
    @pytest.mark.parametrize("backend", BACKENDS)
    def test_reports_a_deletion_the_vault_storage_stopped(
        self, db_session, make_blocked_backup_deletion, backend
    ):
        intent = make_blocked_backup_deletion(backend=backend)

        [found] = blocked_deletions.blocked_backup_deletions(db_session)

        assert (found.intent_id, found.retryable) == (intent.id, True)
        assert found.archive_name == intent.key.rsplit("/", 1)[-1]

    def test_names_the_bucket_of_a_configured_target(
        self, db_session, make_blocked_backup_deletion
    ):
        intent = make_blocked_backup_deletion(
            authorized_at=datetime(2026, 1, 2, 3, 4, 5)
        )

        [found] = blocked_deletions.blocked_backup_deletions(db_session)

        assert found.destination == "bucket"
        assert found.location == "bucket/printstash-backups"
        assert found.version_id == intent.version_id
        assert found.authorized_at == datetime(2026, 1, 2, 3, 4, 5)

    def test_names_the_saved_connection(
        self, db_session, make_blocked_backup_deletion, make_storage_connection
    ):
        connection = make_storage_connection("Offsite MinIO")
        saved = backup_destination.destination_from_connection(connection)
        make_blocked_backup_deletion(
            backend=saved.backend.backend_name,
            namespace=saved.namespace,
            key=saved.key(ARCHIVE),
            provider_ref=saved.provider_ref,
        )

        [found] = blocked_deletions.blocked_backup_deletions(db_session)

        assert found.destination == "Offsite MinIO"
        assert found.location == "test-backups/PrintStash/printstash-backups"

    def test_names_the_bucket_of_a_removed_connection(
        self, db_session, make_blocked_backup_deletion
    ):
        make_blocked_backup_deletion(
            backend="backup-opendal-s3",
            namespace="s3/old-bucket/offsite",
            key=f"s3/old-bucket/offsite/printstash-backups/{ARCHIVE}",
        )

        [found] = blocked_deletions.blocked_backup_deletions(db_session)

        assert found.destination == "old-bucket"
        assert found.location == "old-bucket/offsite/printstash-backups"

    def test_diagnosis_writes_nothing(
        self, db_session, make_blocked_backup_deletion, provider_calls
    ):
        intent = make_blocked_backup_deletion()
        before = _snapshot(db_session, intent)

        blocked_deletions.blocked_backup_deletions(db_session)

        assert not db_session.dirty
        assert not db_session.new
        assert _snapshot(db_session, intent) == before
        assert provider_calls == []

    @pytest.mark.parametrize(
        "other",
        [
            pytest.param({"backend": "s3"}, id="vault-object"),
            pytest.param({"last_error": "storage_provider_mismatch"}, id="provider"),
            pytest.param({"last_error": "storage_reclaim_unsupported"}, id="version"),
            pytest.param({"last_error": "storage_receipt_mismatch"}, id="receipt"),
            pytest.param({"status": "pending"}, id="pending"),
            pytest.param({"status": "completed"}, id="completed"),
        ],
    )
    def test_leaves_out_every_other_deletion(
        self, db_session, make_blocked_backup_deletion, other
    ):
        make_blocked_backup_deletion(**other)

        assert blocked_deletions.blocked_backup_deletions(db_session) == []


INSUFFICIENT_EVIDENCE = [
    pytest.param({"version_id": None}, id="no-version"),
    pytest.param({"version_id": ""}, id="empty-version"),
    pytest.param({"version_id": "null"}, id="null-version"),
    pytest.param({"provider_ref": None}, id="no-provider"),
    pytest.param({"authorization_mode": "guarded"}, id="other-authorization"),
    pytest.param({"proof": None}, id="no-ledger-row"),
    pytest.param({"proof": StorageObjectState.COMMITTED}, id="copy-still-owned"),
]


LIVE_CLAIMS = [
    pytest.param({}, id="other-profile"),
    pytest.param({"provider_ref": None}, id="no-provider"),
    pytest.param({"state": StorageObjectState.PENDING}, id="pending"),
    pytest.param({"state": StorageObjectState.BLOCKED}, id="blocked"),
    pytest.param({"namespace": "alias/printstash-backups/"}, id="bucket-alias"),
    pytest.param(
        {
            "backend": "backup-opendal-s3",
            "namespace": "s3/alias/offsite",
            "key": f"s3/alias/offsite/printstash-backups/{ARCHIVE}",
        },
        id="connection-with-another-root",
    ),
    pytest.param({"size_bytes": None, "token": None}, id="incomplete"),
    pytest.param({"version_id": None}, id="version-not-recorded"),
    pytest.param({"version_id": ""}, id="empty-version"),
]

UNRELATED_CLAIMS = [
    pytest.param({"version_id": "newer-version"}, id="other-version"),
    pytest.param({"version_id": "null"}, id="unversioned-generation"),
    pytest.param({"state": StorageObjectState.RETIRING}, id="retired-copy"),
    pytest.param({"key": "printstash-backups/another.tar.gz"}, id="other-archive"),
    pytest.param(
        {
            "backend": "backup-opendal-webdav",
            "namespace": "webdav/bucket",
            "key": f"webdav/bucket/printstash-backups/{ARCHIVE}",
            "version_id": None,
        },
        id="replica-without-versions",
    ),
    pytest.param(
        {"namespace": "replica/printstash-backups/", "version_id": None},
        id="replica-in-another-bucket",
    ),
]


def _other_identity(intent) -> dict:
    """The intent's version as another configuration of its bucket records it."""
    return {
        "backend": intent.backend,
        "namespace": intent.namespace,
        "key": intent.key,
        "provider_ref": "another-profile",
        "version_id": intent.version_id,
        "size_bytes": intent.size_bytes,
        "object_kind": "backup",
    }


class TestRetryBlockedBackupDeletion:
    @pytest.mark.parametrize("evidence", INSUFFICIENT_EVIDENCE)
    def test_insufficient_evidence_keeps_the_block(
        self, db_session, make_blocked_backup_deletion, provider_calls, evidence
    ):
        intent = make_blocked_backup_deletion(**evidence)
        before = _snapshot(db_session, intent)

        [found] = blocked_deletions.blocked_backup_deletions(db_session)
        with pytest.raises(OperationError, match="backup_deletion_evidence_missing"):
            blocked_deletions.retry_blocked_backup_deletion(db_session, intent.id)

        assert found.retryable is False
        assert _snapshot(db_session, intent) == before
        assert provider_calls == []

    def test_a_live_claim_on_the_same_version_keeps_the_block(
        self,
        db_session,
        make_blocked_backup_deletion,
        make_owned_storage_object,
        provider_calls,
    ):
        intent = make_blocked_backup_deletion()
        make_owned_storage_object(
            backend=intent.backend,
            namespace=intent.namespace,
            key=intent.key,
            provider_ref=intent.provider_ref,
            version_id=intent.version_id,
            size_bytes=intent.size_bytes,
            object_kind="backup",
        )

        with pytest.raises(OperationError, match="backup_deletion_evidence_missing"):
            blocked_deletions.retry_blocked_backup_deletion(db_session, intent.id)

        assert provider_calls == []

    @pytest.mark.parametrize("claim", LIVE_CLAIMS)
    def test_a_claim_under_another_identity_keeps_the_block(
        self,
        db_session,
        make_blocked_backup_deletion,
        make_owned_storage_object,
        provider_calls,
        claim,
    ):
        intent = make_blocked_backup_deletion()
        make_owned_storage_object(**{**_other_identity(intent), **claim})
        before = _snapshot(db_session, intent)

        [found] = blocked_deletions.blocked_backup_deletions(db_session)
        with pytest.raises(OperationError, match="backup_deletion_evidence_missing"):
            blocked_deletions.retry_blocked_backup_deletion(db_session, intent.id)

        assert found.retryable is False
        assert _snapshot(db_session, intent) == before
        assert provider_calls == []

    @pytest.mark.parametrize("claim", UNRELATED_CLAIMS)
    def test_an_unrelated_copy_never_stops_the_retry(
        self,
        db_session,
        make_blocked_backup_deletion,
        make_owned_storage_object,
        provider_calls,
        claim,
    ):
        intent = make_blocked_backup_deletion()
        make_owned_storage_object(**{**_other_identity(intent), **claim})

        assert blocked_deletions.retry_blocked_backup_deletion(db_session, intent.id)

        assert provider_calls == ["retired-version"]

    @pytest.mark.parametrize(
        "binding",
        [
            pytest.param({"provider_ref": "other-profile"}, id="provider"),
            pytest.param({"namespace": "other/printstash-backups/"}, id="bucket"),
            pytest.param({"namespace": "bucket/elsewhere/"}, id="prefix"),
            pytest.param({"key": "elsewhere/archive.tar.gz"}, id="key"),
        ],
    )
    def test_another_target_keeps_the_block(
        self, db_session, make_blocked_backup_deletion, provider_calls, binding
    ):
        intent = make_blocked_backup_deletion(**binding)
        before = _snapshot(db_session, intent)

        with pytest.raises(OperationError, match="backup_deletion_target_unavailable"):
            blocked_deletions.retry_blocked_backup_deletion(db_session, intent.id)

        assert _snapshot(db_session, intent) == before
        assert provider_calls == []

    @pytest.mark.parametrize(
        "other",
        [
            pytest.param({"backend": "s3"}, id="vault-object"),
            pytest.param({"last_error": "storage_provider_mismatch"}, id="provider"),
            pytest.param({"last_error": "storage_reclaim_unsupported"}, id="version"),
        ],
    )
    def test_never_lifts_another_kind_of_block(
        self, db_session, make_blocked_backup_deletion, provider_calls, other
    ):
        intent = make_blocked_backup_deletion(**other)
        before = _snapshot(db_session, intent)

        assert not blocked_deletions.retry_blocked_backup_deletion(
            db_session, intent.id
        )

        assert _snapshot(db_session, intent) == before
        assert provider_calls == []

    def test_an_unknown_deletion_is_not_retried(self, db_session, provider_calls):
        assert not blocked_deletions.retry_blocked_backup_deletion(db_session, 999)
        assert provider_calls == []

    def test_retries_only_the_chosen_deletion(
        self, db_session, make_blocked_backup_deletion, provider_calls
    ):
        chosen = make_blocked_backup_deletion(version_id="chosen")
        other = make_blocked_backup_deletion(version_id="other")
        before = _snapshot(db_session, other)

        assert blocked_deletions.retry_blocked_backup_deletion(db_session, chosen.id)

        assert provider_calls == ["chosen"]
        assert _snapshot(db_session, other) == before

    def test_a_newer_backup_at_the_key_stays_owned(
        self,
        db_session,
        make_blocked_backup_deletion,
        make_owned_storage_object,
        provider_calls,
    ):
        intent = make_blocked_backup_deletion()
        newer = make_owned_storage_object(
            backend=intent.backend,
            namespace=intent.namespace,
            key=intent.key,
            provider_ref=intent.provider_ref,
            version_id="newer-version",
            size_bytes=intent.size_bytes,
            object_kind="backup",
        )

        assert blocked_deletions.retry_blocked_backup_deletion(db_session, intent.id)

        db_session.expire_all()
        kept = db_session.get(OwnedStorageObject, newer.id)
        assert kept.state is StorageObjectState.COMMITTED
        assert provider_calls == ["retired-version"]

    def test_records_who_lifted_the_block(
        self, db_session, make_blocked_backup_deletion, provider_calls
    ):
        intent = make_blocked_backup_deletion()

        blocked_deletions.retry_blocked_backup_deletion(db_session, intent.id)

        [entry] = db_session.exec(
            select(AuditLog).where(AuditLog.action == "backup.retry_deletion")
        ).all()
        assert entry.resource_id == intent.id
