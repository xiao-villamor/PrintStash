"""Adoption needs an explicit, current source and cannot steal pending work."""

import json
from pathlib import Path

import pytest

from app.core.config import _overlay
from app.core.errors import ErrorKind, OperationError
from app.db.models import OwnedStorageObject, StorageObjectState
from app.modules.backups.backup import (
    adoption,
    archive_format,
    catalogue,
    creation,
    targets,
)
from tests.integration._backup_damage import (
    DAMAGE,
    altered,
    live_receipts,
    pack,
    unpack,
)
from tests.integration._backup_harness import seed_model_with_blob


class TestS3Adoption:
    @pytest.mark.parametrize(
        "state", [StorageObjectState.COMMITTED, StorageObjectState.PENDING]
    )
    def test_existing_receipt_cannot_be_adopted_again(self, remote_archive, state):
        proof = remote_archive(state=state)
        with pytest.raises(ValueError, match="backup_already_adopted"):
            adoption.adopt_s3_backup(
                proof.meta.path, source_ref="selected", expected_archive_sha256="a" * 64
            )
        with proof.env.new_session() as session:
            assert session.get(OwnedStorageObject, proof.row_id).state == state

    def test_stale_selection_does_not_update_legacy_receipt(self, remote_archive):
        proof = remote_archive(sha256=None)
        proof.stub.add_response(
            "head_object",
            proof.response(),
            {"Bucket": proof.target.bucket, "Key": proof.meta.path},
        )
        with pytest.raises(ValueError, match="backup_source_ref_mismatch"):
            adoption.adopt_s3_backup(
                proof.meta.path,
                source_ref="another-source",
                expected_archive_sha256="a" * 64,
            )
        with proof.env.new_session() as session:
            assert session.get(OwnedStorageObject, proof.row_id).sha256 is None

    @pytest.mark.parametrize(
        "key",
        [
            "",
            "outside/backup.tar.gz",
            "printstash-backups/",
            "printstash-backups/unrelated.tar.gz",
        ],
    )
    def test_refuses_non_archive_locators(self, remote_archive, key):
        remote_archive()
        with pytest.raises(ValueError, match="backup_key_invalid"):
            adoption.adopt_s3_backup(
                key, source_ref="selected", expected_archive_sha256="a" * 64
            )

    def test_missing_target_is_explicit(self, remote_archive, monkeypatch):
        proof = remote_archive()
        monkeypatch.setattr(targets, "configured_s3_target", lambda: None)
        with pytest.raises(RuntimeError, match="backup_s3_unavailable"):
            adoption.adopt_s3_backup(
                proof.meta.path, source_ref="selected", expected_archive_sha256="a" * 64
            )

    def test_operator_digest_must_match_the_download(self, backup_env, remote_archive):
        archive = creation.create_backup()
        proof = remote_archive(Path(archive.path).read_bytes(), sha256=None)
        source_ref = targets.source_reference(
            location="s3",
            namespace=proof.meta.namespace,
            path=proof.meta.path,
            provider_ref=proof.target.provider_ref,
        )
        proof.stub.add_response(
            "head_object",
            proof.response(),
            {"Bucket": proof.target.bucket, "Key": proof.meta.path},
        )
        body = proof.get()
        with pytest.raises(RuntimeError, match="backup_archive_digest_mismatch"):
            adoption.adopt_s3_backup(
                proof.meta.path, source_ref=source_ref, expected_archive_sha256="0" * 64
            )
        assert body.closed
        with proof.env.new_session() as session:
            assert session.get(OwnedStorageObject, proof.row_id).sha256 is None
        assert list(backup_env.backup_dir.glob(".printstash-s3-adopt-*")) == []


class TestLocalAdoption:
    @pytest.mark.parametrize(
        "filename", ["", "../printstash-backup-x.tar.gz", "unrelated.tar.gz"]
    )
    def test_rejects_ambiguous_or_outside_names(self, backup_env, filename):
        with pytest.raises(ValueError, match="backup_filename_invalid"):
            adoption.adopt_local_backup(filename)

    def test_missing_selected_archive_is_not_adopted(self, backup_env):
        with pytest.raises(FileNotFoundError):
            adoption.adopt_local_backup("printstash-backup-missing.tar.gz")

    @pytest.mark.parametrize("created_at", [None, 20240101, "yesterday"])
    def test_an_archive_without_a_date_is_not_adopted(self, backup_env, created_at):
        """One undated row would break every listing that sorts by date."""
        archive = Path(creation.create_backup().path)
        members = unpack(archive.read_bytes())
        for index, (info, content) in enumerate(members):
            if info.name == "manifest.json":
                manifest = json.loads(content) | {"created_at": created_at}
                members[index] = (info, json.dumps(manifest).encode())
        archive.write_bytes(pack(members))
        receipts = live_receipts(backup_env)

        with pytest.raises(RuntimeError, match="^backup_manifest_invalid$"):
            adoption.adopt_local_backup(archive.name)

        assert live_receipts(backup_env) == receipts
        assert catalogue.list_backups() == []

    def test_an_unreadable_archive_is_unavailable(self, backup_env, monkeypatch):
        archive = Path(creation.create_backup().path)

        def refuse(_path):
            raise PermissionError(archive)

        monkeypatch.setattr(archive_format, "describe_archive", refuse)

        with pytest.raises(OperationError) as refused:
            adoption.adopt_local_backup(archive.name)

        assert refused.value.code == "backup_source_unavailable"
        assert refused.value.kind is ErrorKind.UNAVAILABLE

    def test_bytes_a_receipt_does_not_prove_cannot_replace_that_receipt(
        self, backup_env
    ):
        archive = Path(creation.create_backup().path)
        receipts = live_receipts(backup_env)
        archive.write_bytes(altered(archive.read_bytes()))

        with pytest.raises(RuntimeError, match="^backup_digest_mismatch$"):
            adoption.adopt_local_backup(archive.name)

        assert live_receipts(backup_env) == receipts

    @pytest.mark.parametrize("spelling", ["relative", "symlink"])
    def test_discovery_never_offers_an_owned_archive_under_another_path(
        self, backup_env, monkeypatch, tmp_path, spelling
    ):
        real = backup_env.backup_dir
        real.mkdir(parents=True, exist_ok=True)
        if spelling == "relative":
            monkeypatch.chdir(real.parent)
            configured = Path(real.name)
        else:
            configured = tmp_path / "linked-backups"
            configured.symlink_to(real, target_is_directory=True)
        monkeypatch.setitem(_overlay, "backup_dir", configured)
        seed_model_with_blob(backup_env, name="Owned", content=b"solid owned")

        created = creation.create_backup()

        assert [meta.id for meta in catalogue.list_backups()] == [created.id]
        assert adoption.discover_unowned_local_backups() == []

    @pytest.mark.parametrize("damage", DAMAGE.values(), ids=DAMAGE.keys())
    def test_discovery_never_offers_a_damaged_archive(self, backup_env, damage):
        seed_model_with_blob(backup_env, name="Unowned", content=b"solid unowned")
        meta = creation.create_backup()
        payload = Path(meta.path).read_bytes()
        unowned = backup_env.backup_dir / "printstash-backup-20260101-000000-new.tar.gz"
        unowned.write_bytes(damage(payload))

        assert adoption.discover_unowned_local_backups() == []
