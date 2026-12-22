"""Remote identity and configuration snapshots fail closed on disagreement."""

import pytest

from app.db.models import OwnedStorageObject
from app.modules.backups.backup import contracts, targets


class TestRemoteIdentity:
    @pytest.mark.parametrize(
        ("response", "error"),
        [
            (
                {"ContentLength": 2, "ETag": '"one"', "VersionId": "v1"},
                "backup_remote_size_changed",
            ),
            (
                {"ContentLength": 1, "ETag": '"two"', "VersionId": "v1"},
                "backup_remote_etag_changed",
            ),
            (
                {"ContentLength": 1, "ETag": '"one"', "VersionId": "v2"},
                "backup_remote_version_changed",
            ),
        ],
    )
    def test_response_must_match_every_selected_identity_component(
        self, response, error
    ):
        selected = OwnedStorageObject(
            backend="backup-s3",
            namespace="bucket/printstash-backups/",
            key="printstash-backups/archive.tar.gz",
            object_kind="backup",
            size_bytes=1,
            etag='"one"',
            version_id="v1",
        )

        with pytest.raises(contracts.BackupOwnershipError, match=error):
            targets.require_owned_identity(response, selected)

    def test_version_does_not_hide_an_etag_change(self):
        with pytest.raises(
            contracts.BackupOwnershipError, match="backup_remote_etag_changed"
        ):
            targets._assert_same_s3_identity(
                {"VersionId": "v1", "ETag": "changed"},
                {"VersionId": "v1", "ETag": "selected"},
            )

    def test_config_changing_through_every_retry_cannot_build_a_target(
        self, monkeypatch
    ):
        snapshots = iter(
            [(str(i), "endpoint", "region", "access", "secret") for i in range(4)]
        )
        monkeypatch.setattr(targets, "_backup_s3_config", lambda: next(snapshots))
        with pytest.raises(
            targets.BackupConfigUnstableError, match="backup_s3_config_changed"
        ):
            targets.s3_configuration()

    def test_config_settling_after_an_update_uses_the_whole_new_snapshot(
        self, monkeypatch
    ):
        old = ("old", "endpoint", "region", "access", "secret")
        new = ("new", "endpoint2", "region2", "access2", "secret2")
        snapshots = iter([old, new, new])
        monkeypatch.setattr(targets, "_backup_s3_config", lambda: next(snapshots))
        assert targets.s3_configuration() == new


class _Bucket:
    """Answers every HEAD with one response, keeping the locators it was asked."""

    def __init__(self, head: dict) -> None:
        self.head = head
        self.asked: list[dict] = []

    def head_object(self, **locator) -> dict:
        self.asked.append(locator)
        return self.head


def _target(bucket: _Bucket) -> targets.BackupS3Target:
    return targets.BackupS3Target(client=bucket, bucket="bucket", signature="test")


class TestOwnedArchive:
    @pytest.mark.parametrize(
        ("object_kind", "changed", "expected"),
        [
            pytest.param("backup", {}, True, id="exact"),
            pytest.param("backup", {"ContentLength": 2}, False, id="size"),
            pytest.param("backup", {"ETag": '"two"'}, False, id="etag"),
            pytest.param("backup", {"VersionId": "v2"}, False, id="version"),
            pytest.param("backup", {"Metadata": {}}, False, id="created-by-another"),
            pytest.param("backup-legacy", {"Metadata": {}}, True, id="adopted"),
        ],
    )
    def test_a_target_holds_only_the_recorded_archive(
        self, object_kind, changed, expected
    ):
        row = OwnedStorageObject(
            backend="backup-s3",
            namespace="bucket/printstash-backups/",
            key="printstash-backups/archive.tar.gz",
            object_kind=object_kind,
            token="created",
            size_bytes=1,
            etag='"one"',
            version_id="v1",
        )
        head = {
            "ContentLength": 1,
            "ETag": '"one"',
            "VersionId": "v1",
            "Metadata": {"printstash-create-token": "created"},
        }
        bucket = _Bucket({**head, **changed})

        assert _target(bucket).holds(row) is expected
        assert bucket.asked == [{"Bucket": "bucket", "Key": row.key, "VersionId": "v1"}]

    @pytest.mark.parametrize(
        ("key", "expected"),
        [
            ("printstash-backups/a.tar.gz", "bucket/printstash-backups/"),
            ("nexus3d-backups/a.tar.gz", "bucket/nexus3d-backups/"),
            ("files/a.tar.gz", None),
        ],
    )
    def test_only_a_reserved_key_has_a_namespace(self, key, expected):
        assert _target(_Bucket({})).namespace_for(key) == expected

    def test_an_object_without_an_identity_is_not_observed(self):
        with pytest.raises(RuntimeError, match="backup_remote_identity_unavailable"):
            _target(_Bucket({"ContentLength": 1})).observe("printstash-backups/a")


class TestSelectedTarget:
    def test_a_target_is_refused_once_its_settings_change(self, monkeypatch):
        selected = ("bucket", "https://s3.example", "auto", "access", "secret")
        monkeypatch.setattr(
            targets, "_backup_s3_config", lambda: ("other", *selected[1:])
        )

        with pytest.raises(RuntimeError, match="backup_target_changed"):
            targets.s3_target_for(selected)
