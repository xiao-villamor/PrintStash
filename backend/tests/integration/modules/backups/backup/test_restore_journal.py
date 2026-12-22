"""A restore that dies anywhere comes back whole, on one side or the other."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.modules.backups.backup import (
    creation,
    recovery,
    restore,
    restore_journal,
    snapshot,
)
from app.runtime import maintenance
from tests.integration._backup_harness import (
    BackupEnv,
    read_model_names,
    seed_model_with_blob,
)


class TestAppendRestoreJournal:
    def test_recovers_from_a_record_the_process_did_not_finish(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, key = seed_model_with_blob(backup_env, name="Bracket", content=b"solid")
        backup_id = creation.create_backup().id
        Path(key).unlink()

        def die(_path: Path) -> None:
            raise KeyboardInterrupt

        with monkeypatch.context() as dying:
            dying.setattr(snapshot, "_restore_database_from_path", die)
            with pytest.raises(KeyboardInterrupt):
                restore.restore_backup(backup_id)
        journal = backup_env.backup_dir / f".restore-{backup_id}.journal"
        journal.write_bytes(journal.read_bytes()[:-40])
        maintenance.reset_for_tests()

        assert recovery.inspect_restore_recovery() is True
        restore.restore_backup(backup_id)

        assert not journal.exists()
        assert not maintenance.restore_in_progress()
        assert read_model_names(backup_env) == ["Bracket"]
        assert Path(key).read_bytes() == b"solid"

    def test_a_record_without_its_newline_is_kept(self, tmp_path: Path) -> None:
        journal = tmp_path / ".restore-whole.journal"
        journal.write_bytes(b'{"event": "started"}')

        restore_journal._append_restore_journal(journal, {"event": "complete"})

        assert journal.read_text().splitlines() == [
            '{"event": "started"}',
            '{"event": "complete"}',
        ]
