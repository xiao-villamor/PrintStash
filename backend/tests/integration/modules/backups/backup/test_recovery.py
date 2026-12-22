"""A start after an interrupted restore keeps what recovery needs, and only that.

A journal that announces an operation holds maintenance until an administrator
finishes the restore. Whatever the dead process left that recovery will never
read is private bytes nobody else deletes: a copy of the whole library, or a
maintenance gate no request can open.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from alembic import command
from app.db.migrate import _alembic_config
from app.modules.backups.backup import creation, recovery, restore
from app.runtime.maintenance import restore_in_progress
from tests.integration._backup_harness import (
    BackupEnv,
    read_model_names,
    seed_model_with_blob,
)


@pytest.fixture
def archived(backup_env: BackupEnv) -> tuple[str, Path]:
    """A backup of one model whose file has since been lost."""
    command.stamp(_alembic_config(f"sqlite:///{backup_env.db_file}"), "head")
    _, key = seed_model_with_blob(backup_env, name="Bracket", content=b"solid")
    backup_id = creation.create_backup().id
    Path(key).unlink()
    return backup_id, Path(key)


class TestInspectRestoreRecovery:
    @pytest.mark.parametrize(
        "first_record",
        [
            pytest.param(b"", id="created"),
            pytest.param(b'{"archive_sha256": "0f1e', id="half-written"),
        ],
    )
    def test_a_restore_that_never_started_holds_nothing(
        self, backup_env: BackupEnv, archived: tuple[str, Path], first_record: bytes
    ) -> None:
        backup_id, blob = archived
        journal = backup_env.backup_dir / f".restore-{backup_id}.journal"
        journal.write_bytes(first_record)

        assert recovery.inspect_restore_recovery() is False

        assert not journal.exists()
        restore.restore_backup(backup_id)
        assert not restore_in_progress()
        assert read_model_names(backup_env) == ["Bracket"]
        assert blob.read_bytes() == b"solid"

    def test_the_marker_of_an_earlier_restore_does_not_hold_maintenance(
        self, backup_env: BackupEnv, archived: tuple[str, Path]
    ) -> None:
        """Restoring a backup again finds the marker its last restore left."""
        backup_id, _ = archived
        restore.restore_backup(backup_id)
        journal = backup_env.backup_dir / f".restore-{backup_id}.journal"
        journal.touch()

        assert recovery.inspect_restore_recovery() is False

        restore.restore_backup(backup_id)
        assert not restore_in_progress()

    def test_a_damaged_journal_still_holds_maintenance(
        self, backup_env: BackupEnv
    ) -> None:
        journal = backup_env.backup_dir / ".restore-damaged.journal"
        journal.write_bytes(b"\x00" * 64)

        assert recovery.inspect_restore_recovery() is True

        assert journal.read_bytes() == b"\x00" * 64

    def test_removes_the_staging_of_a_dead_restore(self, backup_env: BackupEnv) -> None:
        staging = backup_env.backup_dir / ".printstash-restore-dead"
        (staging / "rollback").mkdir(parents=True)
        (staging / "db.sqlite3").write_bytes(b"a copy of every table")
        (staging / "blob-00000000").write_bytes(b"a copy of every file")

        recovery.inspect_restore_recovery()

        assert not staging.exists()
