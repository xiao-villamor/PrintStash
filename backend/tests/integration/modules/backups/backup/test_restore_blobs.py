"""Collision preflight preserves all destination bytes and recovery evidence."""

import hashlib
from pathlib import Path

import pytest

from app.modules.backups.backup import contracts, creation, restore, restore_blobs
from app.modules.storage.storage_backend import local
from app.modules.storage.storage_backend.runtime import get_backend
from app.runtime.maintenance import RestoreConflictError
from tests.integration._backup_harness import BackupEnv, seed_model_with_blob


class TestCollisionPreflight:
    @pytest.mark.parametrize("case", ["duplicate", "changed-bytes", "wrong-intent"])
    def test_rejects_conflicts_before_publication(self, backup_env, tmp_path, case):
        backend = get_backend()
        key = str(backup_env.data_dir / "part.stl")
        staged = tmp_path / "part.stl"
        staged.write_bytes(b"restored")
        blob = contracts._StagedBlob(
            key=key,
            path=staged,
            size=8,
            sha256=hashlib.sha256(b"restored").hexdigest(),
            namespace=backend.namespace_for(key),
        )
        journal = None
        blobs = [blob, blob] if case == "duplicate" else [blob]
        if case != "duplicate":
            backend.write_bytes(b"operator bytes", key)
        if case == "wrong-intent":
            journal = contracts._RestoreJournalState(
                started={},
                intents={key: {"sha256": "wrong"}},
                published={},
                generations={},
            )
        with pytest.raises(RestoreConflictError):
            restore_blobs._apply_staged_blobs(
                blobs, tmp_path / "rollback", journal_state=journal
            )
        assert staged.read_bytes() == b"restored"
        assert backend.exists(key) is (case != "duplicate")
        if case != "duplicate":
            assert b"".join(backend.stream_chunks(key)) == b"operator bytes"


class TestInterruptedPublication:
    def test_recovery_removes_the_partial_copy_it_replaces(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, key = seed_model_with_blob(backup_env, name="Bracket", content=b"solid")
        backup_id = creation.create_backup().id
        blob = Path(key)
        blob.unlink()

        def die(*_args: object, **_options: object) -> None:
            (blob.parent / ".printstash-create-dead").write_bytes(b"so")
            raise KeyboardInterrupt

        with monkeypatch.context() as dying:
            dying.setattr(local, "publish_staged_file", die)
            with pytest.raises(KeyboardInterrupt):
                restore.restore_backup(backup_id)

        restore.restore_backup(backup_id)

        assert blob.read_bytes() == b"solid"
        assert list(blob.parent.iterdir()) == [blob]
