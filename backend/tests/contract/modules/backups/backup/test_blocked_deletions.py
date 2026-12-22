"""A retried backup deletion removes one exact version, over the real clients.

The deletions 0.15.0 to 0.17.1 stopped by mistake are lifted one at a time.
boto3 and OpenDAL speak to a versioned bucket here, so a request that named the
key instead of the version would leave a marker or remove the newer copy.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from sqlmodel import Session

from app.core.config import _overlay
from app.core.errors import OperationError
from app.db.models import StorageConnection, StorageDeleteIntent
from app.modules.backups import backup_destination
from app.modules.backups.backup import targets
from app.modules.backups.backup.blocked_deletions import (
    retry_blocked_backup_deletion,
)
from app.modules.storage.storage_backend.contracts import CreationReceipt
from app.modules.storage.storage_ownership import (
    complete_publication,
    reserve_publication,
)
from tests.factories import build_blocked_backup_deletion, build_storage_connection
from tests.fakes.versioned_s3 import VersionedS3, versioned_s3

ARCHIVE = "printstash-backup-20260101-000000-abc123.tar.gz"


@dataclass
class Destination:
    store: VersionedS3
    session: Session
    binding: dict[str, str]
    locator: str
    connection: StorageConnection | None

    def second_identity(self, endpoint: str) -> dict[str, str]:
        """The same bucket path as a second active configuration records it."""
        if self.connection is None:
            saved = dict(_overlay)
            _overlay.update(
                {"backup_s3_endpoint_url": endpoint, "backup_s3_region": "auto"}
            )
            target = targets._get_backup_s3_target()
            assert target is not None
            _overlay.update(saved)
            return {**self.binding, "provider_ref": target.provider_ref}
        connection = _connection(self.session, endpoint=endpoint)
        saved = backup_destination.destination_from_connection(connection)
        return {**self.binding, "provider_ref": saved.provider_ref}

    def list_under_second_identity(self, endpoint: str) -> None:
        """Commit the retired version as a backup the second configuration lists."""
        binding = self.second_identity(endpoint)
        assert binding["provider_ref"] != self.binding["provider_ref"]
        reservation = reserve_publication(
            self.session,
            **binding,
            object_kind="backup",
            expected_size=4,
            sha256="a" * 64,
            token="rival-token",
        )
        self.session.commit()
        complete_publication(
            self.session,
            reservation,
            CreationReceipt(**binding, size=4, token="rival-token", version_id="old"),
            object_kind="backup",
            sha256="a" * 64,
            provider_ref=binding["provider_ref"],
        )
        self.session.commit()

    def block(self, **overrides) -> int:
        intent = build_blocked_backup_deletion(
            self.session, **{**self.binding, "version_id": "old", **overrides}
        )
        assert intent.id is not None
        return intent.id

    def intent(self, intent_id: int) -> StorageDeleteIntent:
        self.session.expire_all()
        row = self.session.get(StorageDeleteIntent, intent_id)
        assert row is not None
        return row

    def move(self) -> None:
        """Point the saved destination at another bucket."""
        if self.connection is None:
            _overlay["backup_s3_bucket"] = "other"
            return
        config = json.loads(self.connection.config_json)
        self.connection.config_json = json.dumps({**config, "bucket": "other"})
        self.session.add(self.connection)
        self.session.commit()

    def disconnect(self) -> None:
        if self.connection is None:
            _overlay["backup_s3_bucket"] = ""
            return
        self.connection.enabled = False
        self.session.add(self.connection)
        self.session.commit()


def _connection(session: Session, *, endpoint: str) -> StorageConnection:
    connection = build_storage_connection(session)
    connection.config_json = json.dumps(
        {
            "provider": "s3_self_hosted",
            "bucket": "bucket",
            "root": "offsite",
            "region": "us-east-1",
            "endpoint_url": endpoint,
            "addressing_style": "path",
        }
    )
    session.add(connection)
    session.commit()
    return connection


@pytest.fixture(params=["s3", "opendal"])
def destination(request, db_session: Session) -> Iterator[Destination]:
    with versioned_s3() as store:
        if request.param == "s3":
            _overlay.update(
                {
                    "backup_s3_bucket": "bucket",
                    "backup_s3_endpoint_url": store.endpoint,
                    "backup_s3_region": "us-east-1",
                    "backup_s3_access_key": "test-access",
                    "backup_s3_secret_key": "test-secret",
                }
            )
            target = targets._get_backup_s3_target()
            assert target is not None
            key = targets._backup_s3_key(ARCHIVE)
            binding = {
                "backend": "backup-s3",
                "namespace": "bucket/printstash-backups/",
                "key": key,
                "provider_ref": target.provider_ref,
            }
            locator = f"bucket/{key}"
            connection = None
        else:
            connection = _connection(db_session, endpoint=store.endpoint)
            saved = backup_destination.destination_from_connection(connection)
            binding = {
                "backend": saved.backend.backend_name,
                "namespace": saved.namespace,
                "key": saved.key(ARCHIVE),
                "provider_ref": saved.provider_ref,
            }
            locator = f"bucket/offsite/printstash-backups/{ARCHIVE}"
        store.put(locator, "old", b"old!")
        store.put(locator, "new", b"new!")
        yield Destination(store, db_session, binding, locator, connection)


class TestRetryBlockedBackupDeletion:
    def test_a_newer_object_with_the_same_key_survives(self, destination):
        intent_id = destination.block()

        assert retry_blocked_backup_deletion(destination.session, intent_id)

        assert destination.store.objects == {destination.locator: {"new": b"new!"}}
        assert destination.store.markers == []
        assert destination.store.requests == [("DELETE", destination.locator, "old")]
        settled = destination.intent(intent_id)
        assert (settled.status, settled.last_error) == ("completed", None)

    def test_repeating_the_retry_calls_the_provider_once(self, destination):
        intent_id = destination.block()

        first = retry_blocked_backup_deletion(destination.session, intent_id)
        second = retry_blocked_backup_deletion(destination.session, intent_id)

        assert (first, second) == (True, True)
        assert len(destination.store.requests) == 1

    def test_settles_a_version_an_earlier_attempt_already_removed(self, destination):
        intent_id = destination.block(attempts=1)
        del destination.store.objects[destination.locator]["old"]

        assert retry_blocked_backup_deletion(destination.session, intent_id)

        assert destination.store.objects == {destination.locator: {"new": b"new!"}}

    @pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
    def test_a_version_listed_under_another_identity_survives(self, destination, host):
        intent_id = destination.block()
        destination.list_under_second_identity(
            destination.store.endpoint.replace("127.0.0.1", host)
        )

        with pytest.raises(OperationError, match="backup_deletion_evidence_missing"):
            retry_blocked_backup_deletion(destination.session, intent_id)

        assert destination.store.requests == []
        assert destination.intent(intent_id).status == "blocked"

    @pytest.mark.parametrize("change", ["move", "disconnect"])
    def test_a_changed_destination_keeps_the_block(self, destination, change):
        intent_id = destination.block()
        getattr(destination, change)()

        with pytest.raises(OperationError, match="backup_deletion_target_unavailable"):
            retry_blocked_backup_deletion(destination.session, intent_id)

        kept = destination.intent(intent_id)
        assert (kept.status, kept.last_error) == ("blocked", "storage_backend_mismatch")
        assert destination.store.requests == []

    def test_a_refusing_provider_leaves_the_exact_deletion_for_the_hourly_pass(
        self, destination
    ):
        intent_id = destination.block()
        destination.store.denied = True

        for _ in range(2):
            with pytest.raises(OperationError, match="backup_deletion_pending"):
                retry_blocked_backup_deletion(destination.session, intent_id)

        waiting = destination.intent(intent_id)
        assert (waiting.status, waiting.version_id) == ("retry", "old")
        assert waiting.next_attempt_at is not None
        assert destination.store.requests == [("DELETE", destination.locator, "old")]
        assert set(destination.store.objects[destination.locator]) == {"old", "new"}
