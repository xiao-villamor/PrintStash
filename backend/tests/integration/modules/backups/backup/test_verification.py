"""A verified backup is one a restore could use, and a failed check says why.

An operator deletes older copies on the strength of a verification, and the
Vault audit trusts the same answer. A damaged copy reported valid, or an
unreadable disk reported as damage, costs them the backup they needed.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

import app.modules.backups.backup.catalogue as backup_catalogue
import app.modules.backups.backup.creation as backup_creation
import app.modules.backups.backup.downloads as backup_downloads
from app.core.errors import ErrorKind, OperationError
from app.db.models import OwnedStorageObject
from app.modules.backups import backup_runs
from app.modules.backups.backup.contracts import (
    BackupDownloadError,
    BackupOwnershipError,
)
from app.modules.backups.backup.verification import (
    verify_backup,
    verify_backup_ownership,
)
from app.modules.backups.backup_destination import BackupDestinationError
from tests.factories import build_owned_storage_object
from tests.integration._backup_damage import DAMAGE, altered, own_damaged_copy
from tests.integration._backup_harness import BackupEnv, seed_model_with_blob


@pytest.fixture
def stored(backup_env: BackupEnv):
    """One real archive of a vault holding one model, owned by its receipt."""
    seed_model_with_blob(backup_env, name="Stored", content=b"solid stored\n")
    return backup_creation.create_backup()


def _receipt_id(env: BackupEnv, archive: str) -> int:
    from sqlmodel import select

    from app.db.models import OwnedStorageObject, StorageObjectState

    with env.new_session() as session:
        row_id = session.exec(
            select(OwnedStorageObject.id).where(
                OwnedStorageObject.key == archive,
                OwnedStorageObject.state == StorageObjectState.COMMITTED,
            )
        ).one()
    assert row_id is not None
    return row_id


def _verified_at(run_id: str) -> str | None:
    return backup_runs.run_detail(run_id)["destinations"][0]["verified_at"]


class TestVerifyBackup:
    def test_bytes_the_receipt_does_not_prove_are_refused(self, stored) -> None:
        archive = Path(stored.path)
        archive.write_bytes(altered(archive.read_bytes()))

        result = verify_backup(stored.id)

        assert result.valid is False
        assert result.findings == [
            {"code": "backup_digest_mismatch", "member": "archive"}
        ]

    def test_an_explicit_owned_archive_answers_to_its_receipt(self, stored) -> None:
        """The migration proof verifies by path; the receipt still applies."""
        archive = Path(stored.path)
        archive.write_bytes(altered(archive.read_bytes()))

        result = verify_backup(stored.id, archive_path=archive, record_audit=False)

        assert result.valid is False

    def test_a_receipt_from_other_storage_does_not_apply(
        self, backup_env: BackupEnv, stored
    ) -> None:
        """Two storages can hold a receipt for one path; only this one's counts."""
        with backup_env.new_session() as session:
            session.delete(
                session.get_one(
                    OwnedStorageObject, _receipt_id(backup_env, stored.path)
                )
            )
            session.commit()
            build_owned_storage_object(
                session,
                backend="local",
                key=stored.path,
                object_kind="backup",
                provider_ref="0" * 64,
                sha256="0" * 64,
                namespace="elsewhere",
            )

        result = verify_backup(
            stored.id, archive_path=Path(stored.path), record_audit=False
        )

        assert result.findings == []

    def test_refused_bytes_keep_the_last_good_verification(self, stored) -> None:
        assert verify_backup(stored.id).valid is True
        last_good = _verified_at(stored.run_id)
        assert last_good is not None
        archive = Path(stored.path)
        archive.write_bytes(altered(archive.read_bytes()))

        assert verify_backup(stored.id).valid is False

        assert _verified_at(stored.run_id) == last_good

    def test_refused_bytes_never_reach_the_run_ledger(
        self, stored, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        recorded: list[dict] = []
        monkeypatch.setattr(
            backup_runs, "record_verification", lambda **call: recorded.append(call)
        )
        archive = Path(stored.path)
        archive.write_bytes(altered(archive.read_bytes()))

        verify_backup(stored.id)

        assert recorded == []

    def test_an_unreadable_source_is_unavailable_rather_than_damaged(
        self, stored, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Opening a directory is an ``OSError``, for root as well."""
        monkeypatch.setattr(
            backup_catalogue, "get_backup_archive_path", lambda _id: tmp_path
        )

        with pytest.raises(OperationError) as refused:
            verify_backup(stored.id)

        assert (refused.value.code, refused.value.kind) == (
            "backup_source_unavailable",
            ErrorKind.UNAVAILABLE,
        )

    @pytest.mark.parametrize(
        "failure",
        [
            BackupDownloadError("backup_download_digest_mismatch"),
            BackupDestinationError("backup_remote_read_failed"),
            BackupOwnershipError("backup_remote_etag_changed"),
            ClientError({"Error": {"Code": "500"}}, "GetObject"),
            EndpointConnectionError(endpoint_url="https://storage.invalid"),
            PermissionError("cache"),
        ],
        ids=["digest", "opendal-read", "ownership", "s3-get", "offline", "disk"],
    )
    def test_a_source_that_cannot_be_downloaded_is_unavailable(
        self, stored, monkeypatch: pytest.MonkeyPatch, failure: Exception
    ) -> None:
        def refuse(_meta, **_options):
            raise failure

        monkeypatch.setattr(backup_downloads, "_download_backup_to_local", refuse)

        with pytest.raises(OperationError) as refused:
            verify_backup(stored.id)

        assert (refused.value.code, refused.value.kind) == (
            "backup_source_unavailable",
            ErrorKind.UNAVAILABLE,
        )

    def test_a_missing_backup_is_not_reported_as_unavailable(self, backup_env) -> None:
        with pytest.raises(FileNotFoundError):
            verify_backup("absent")

    def test_successive_verifications_leave_no_temporary_files(
        self, stored, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(scratch))

        for _attempt in range(3):
            assert verify_backup(stored.id).valid is True

        assert list(scratch.iterdir()) == []


class TestVerifyBackupOwnership:
    def test_an_intact_owned_copy_is_valid(self, backup_env: BackupEnv, stored) -> None:
        result = verify_backup_ownership(_receipt_id(backup_env, stored.path))

        assert result.status == "valid"

    @pytest.mark.parametrize("damage", DAMAGE.values(), ids=DAMAGE.keys())
    def test_a_damaged_copy_is_corrupt(
        self, backup_env: BackupEnv, stored, damage
    ) -> None:
        archive = Path(stored.path)
        own_damaged_copy(backup_env, archive, damage(archive.read_bytes()))

        result = verify_backup_ownership(_receipt_id(backup_env, stored.path))

        assert result.status == "corrupt"

    def test_a_copy_that_differs_from_its_receipt_is_a_digest_failure(
        self, backup_env: BackupEnv, stored
    ) -> None:
        archive = Path(stored.path)
        archive.write_bytes(altered(archive.read_bytes()))

        result = verify_backup_ownership(_receipt_id(backup_env, stored.path))

        assert result.status == "digest"

    def test_an_absent_copy_is_missing(self, backup_env: BackupEnv, stored) -> None:
        Path(stored.path).unlink()

        result = verify_backup_ownership(_receipt_id(backup_env, stored.path))

        assert result.status == "missing"

    def test_an_unreadable_copy_is_inaccessible(
        self, backup_env: BackupEnv, stored
    ) -> None:
        archive = Path(stored.path)
        archive.unlink()
        archive.mkdir()

        result = verify_backup_ownership(_receipt_id(backup_env, stored.path))

        assert result.status == "inaccessible"

    def test_a_remote_copy_that_changed_in_place_is_a_digest_failure(
        self, remote_archive
    ) -> None:
        """Same size and ETag: only the bytes give the replacement away."""
        proof = remote_archive()
        proof.head()
        proof.get(b"X" * len(proof.payload))

        result = verify_backup_ownership(proof.row_id)

        assert (result.status, result.error) == (
            "digest",
            "backup_download_digest_mismatch",
        )

    def test_an_unrelated_failure_is_not_reported_as_damage(
        self, remote_archive, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proof = remote_archive()

        def broken(_meta):
            raise RuntimeError("programming error")

        monkeypatch.setattr(backup_downloads, "_download_backup_to_local", broken)

        with pytest.raises(RuntimeError, match="^programming error$"):
            verify_backup_ownership(proof.row_id)
